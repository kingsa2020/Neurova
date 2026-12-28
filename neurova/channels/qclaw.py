"""
QClaw 消息渠道适配器

实现 QClaw 消息的发送和接收逻辑。
通过 QClaw 网关与 QClaw 管家通信。
"""

import asyncio
import hmac
import json
from neurova.core.logger import get_logger
import time
from datetime import datetime
from typing import Any, Dict, Optional

logger = get_logger(__name__)

try:
    import requests

    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False
    logger.warning("requests 库未安装，QClaw 适配器将使用模拟模式")

from neurova.channels import ChannelAdapter, ContentType, MessageChannel, UnifiedMessage
from neurova.channels.access_policy import normalizeWhitelist, truthySetting
from neurova.channels.base import ChannelConfig, ChannelMessage
from neurova.channels.qclaw_service import get_qclaw_service

class QClawAdapter(ChannelAdapter):
    """
    QClaw 消息渠道适配器

    通过 QClaw 网关与 QClaw 管家通信。
    支持文本、图片、语音、视频等消息类型。
    """

    inboundSupported = True
    inboundReason = ""

    @property
    def channel(self) -> MessageChannel:
        """返回渠道类型"""
        return MessageChannel.QCLAW

    def __init__(self, config: ChannelConfig):
        """初始化 QClaw 适配器"""
        super().__init__(config)
        
        # 认证相关
        self.app_id = config.app_id
        self.app_secret = config.app_secret
        self.access_token = ""
        self.token_expire_time = 0

        # Webhook 验签令牌（未配置即 fail-closed 拒绝入站回调）
        self.webhook_token = str(getattr(config, "webhook_token", "") or "")

        # 公共渠道配置（与 Gen2 适配器同一口径：策略字段落在实例属性上）
        extra = dict(getattr(config, "extra", {}) or {})
        self.bot_prefix = str(extra.get("bot_prefix", "Kai") or "Kai")
        self.show_tool_messages = truthySetting(extra.get("show_tool_messages"), True)
        self.show_thinking = truthySetting(extra.get("show_thinking"), True)
        self.media_directory = str(extra.get("media_directory", "") or "")
        self.private_chat_strategy = str(extra.get("private_chat_strategy", "open") or "open")
        self.group_chat_strategy = str(extra.get("group_chat_strategy", "open") or "open")
        self.require_mention = truthySetting(extra.get("require_mention"), False)
        self.whitelist_users = sorted(normalizeWhitelist(extra.get("whitelist_users")))

        # 绑定ID（用于多用户隔离）
        self.binding_id = None

        # QClaw 服务
        self.qclaw_service = None

        logger.info("QClaw 适配器已初始化")

    def authenticate(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """
        认证 QClaw 渠道

        参数:
            config: 可选的配置字典，包含:
                - binding_id: 绑定记录ID（用于多用户隔离）
                如果未提供，使用构造函数中的配置

        返回:
            认证成功返回 True
        """
        # 如果提供了额外配置，更新绑定ID
        if config:
            self.binding_id = config.get("binding_id", self.binding_id)

        if not self.app_id or not self.app_secret:
            logger.error("QClaw 认证失败: 缺少 app_id 或 app_secret")
            return False

        # 获取 QClaw 服务
        self.qclaw_service = get_qclaw_service()

        # NEW-E-3：取 access_token 本身即完成凭证校验（网关仅在凭证有效时签发）；
        # 不再先 verify_credentials 再 get_access_token 串行两次认证请求。
        access_token = self.qclaw_service.get_access_token(self.app_id, self.app_secret)

        if not access_token:
            logger.error("QClaw 认证失败: 无法获取 access_token")
            return False

        self.access_token = access_token
        logger.info("QClaw 认证成功 (app_id: %s****)", self.app_id[:4])
        return True

    async def connect(self) -> bool:
        """
        建立与 QClaw 的连接

        QClaw 使用 Webhook 模式，无需主动建立连接。
        认证信息通过 authenticate() 方法设置。

        返回:
            bool: 连接是否成功（认证成功即为连接成功）
        """
        if not self.app_id or not self.app_secret:
            logger.warning("QClaw connect: 未配置 app_id/app_secret")
            return False
        # QClaw 使用 Webhook 模式，连接即认证
        result = self.authenticate()
        if result:
            self._connected = True
        return result

    async def disconnect(self):
        """断开连接并清理资源"""
        self._connected = False
        self.access_token = ""
        self.qclaw_service = None
        logger.info("QClaw 适配器已断开连接")

    async def send_message(
        self,
        chat_id: str,
        content: str,
        message_type: str = "text",
        **kwargs,
    ) -> Optional[str]:
        """
        发送消息到 QClaw（异步接口）

        参数:
            chat_id: 会话 ID
            content: 消息内容
            message_type: 消息类型 (text, image, file)
            **kwargs: 额外参数

        返回:
            str: 消息ID，失败返回 None
        """
        if not self.qclaw_service:
            logger.error("QClaw 服务未初始化")
            return None

        # P1-16: 服务层内部是 requests 同步 HTTP（取 accessToken + 发送），
        # 直调会阻塞事件循环——下沉工作线程。
        result = await asyncio.to_thread(
            self.qclaw_service.send_message,
            app_id=self.app_id,
            app_secret=self.app_secret,
            chat_id=chat_id,
            content=content,
            content_type=message_type,
        )

        if result["success"]:
            return result.get("message_id")
        else:
            logger.error("消息发送失败: %s", result.get("error"))
            return None

    def send_message_sync(self, message: UnifiedMessage) -> bool:
        """
        发送消息到 QClaw（同步接口，兼容旧代码）

        参数:
            message: 统一消息对象

        返回:
            发送成功返回 True
        """
        if not self.qclaw_service:
            logger.error("QClaw 服务未初始化")
            return False

        # 获取 chat_id（从消息元数据中）
        chat_id = message.metadata.get("chat_id", "")
        if not chat_id:
            logger.error("发送消息失败: 缺少 chat_id")
            return False

        # 根据内容类型发送不同消息
        if message.content_type == ContentType.TEXT:
            result = self.qclaw_service.send_message(
                app_id=self.app_id,
                app_secret=self.app_secret,
                chat_id=chat_id,
                content=message.content,
                content_type="text",
            )
        elif message.content_type == ContentType.IMAGE:
            # 发送图片
            result = self._send_media_message(chat_id, message, "image")
        elif message.content_type == ContentType.VOICE:
            # 发送语音
            result = self._send_media_message(chat_id, message, "voice")
        elif message.content_type == ContentType.VIDEO:
            # 发送视频
            result = self._send_media_message(chat_id, message, "video")
        elif message.content_type == ContentType.FILE:
            # 发送文件
            result = self._send_media_message(chat_id, message, "file")
        else:
            logger.warning("不支持的消息类型: %s", message.content_type)
            return False

        if result["success"]:
            logger.debug("消息发送成功: %s", result.get('message_id'))
            return True
        else:
            logger.error("消息发送失败: %s", result.get('error'))
            return False

    def verify_webhook_token(self, token: str) -> None:
        """核验 QClaw Webhook 回调令牌（恒定时间比对，未配置即 fail-closed）。

        回调入口与多实例凭据谓词都走这一份判据；不通过统一抛 ValueError，
        由 webhook 端点翻成 403，绝不在投递前放行。
        """
        configured = str(self.webhook_token or "")
        provided = str(token or "")
        if not configured:
            raise ValueError(
                "QClaw webhook rejected: webhook_token is not configured (fail-closed)"
            )
        if not hmac.compare_digest(provided, configured):
            raise ValueError(
                "QClaw webhook rejected: missing or bad X-QClaw-Webhook-Token"
            )

    def buildInboundMessage(self, data: Dict[str, Any]) -> ChannelMessage:
        """QClaw 回调体 → 统一渠道消息（入站唯一内容面）。"""
        if not isinstance(data, dict):
            raise ValueError("QClaw webhook payload must be a JSON object")
        chat_id = str(data.get("chat_id") or "").strip()
        if not chat_id:
            raise ValueError("QClaw webhook payload missing chat_id")
        sender = data.get("from") or {}
        if not isinstance(sender, dict):
            sender = {}
        sender_id = str(sender.get("id") or data.get("user_id") or "unknown")
        sender_name = str(sender.get("name") or sender_id)
        message_id = str(data.get("message_id") or f"qclaw_{int(time.time() * 1000)}")
        content = data.get("content", "")
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        msg_type = str(data.get("type") or "text")
        chat_type = str(data.get("chat_type") or "p2p")
        return self._make_message(
            message_id=message_id,
            sender_id=sender_id,
            sender_name=sender_name,
            content=content,
            chat_id=chat_id,
            chat_type=chat_type,
            message_type=msg_type,
            raw_event=data,
            metadata={"chat_id": chat_id},
        )

    def parse_raw_message(self, raw_data: Any) -> ChannelMessage:
        """解析 QClaw 原始消息（字典或 JSON 字符串）→ ChannelMessage。"""
        if isinstance(raw_data, str):
            try:
                data = json.loads(raw_data)
            except json.JSONDecodeError as exc:
                raise ValueError(f"QClaw message is not valid JSON: {exc}") from exc
        else:
            data = raw_data
        message = self.buildInboundMessage(data)
        logger.debug("解析 QClaw 消息: %s, 类型: %s", message.message_id, message.message_type)
        return message

    def get_channel_config(self) -> Dict[str, Any]:
        """获取渠道配置信息"""
        return {
            "app_id": f"{self.app_id[:4]}****{self.app_id[-4:]}" if self.app_id else "",
            "authenticated": bool(self.access_token),
            "binding_id": self.binding_id,
        }

    def _send_media_message(self, chat_id: str, message: UnifiedMessage, media_type: str) -> Dict[str, Any]:
        """发送媒体消息（HTTP 细节收口在 QClawService.send_media）。"""
        if not self.qclaw_service:
            return {"success": False, "error": "QClaw 服务未初始化"}

        file_url = message.file_url
        if not file_url and message.content_type == ContentType.AI_IMAGE:
            file_url = message.metadata.get("image_url", "")
        if not file_url:
            return {"success": False, "error": "缺少媒体文件 URL"}

        try:
            return self.qclaw_service.send_media(
                app_id=self.app_id,
                app_secret=self.app_secret,
                chat_id=chat_id,
                media_type=media_type,
                file_url=file_url,
                caption=message.content,
            )
        except Exception as e:  # noqa: BLE001 - 发送失败以结果字典如实返回
            logger.error("发送媒体消息到 QClaw 失败: %s", e)
            return {"success": False, "error": str(e)}


def create_qclaw_adapter(
    app_id: str,
    app_secret: str,
    use_stream: bool = True,
    extra: Optional[Dict[str, Any]] = None,
) -> QClawAdapter:
    """创建 QClaw 适配器的工厂函数"""
    config = ChannelConfig(
        channel_type="qclaw",
        app_id=app_id,
        app_secret=app_secret,
        use_stream=use_stream,
        extra=extra or {},
    )
    adapter = QClawAdapter(config)
    # 自动认证
    if app_id and app_secret:
        adapter.authenticate()
    return adapter
