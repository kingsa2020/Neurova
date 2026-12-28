from __future__ import annotations

"""
渠道适配器基类

定义所有渠道适配器的公共接口和数据模型。
这是一个深度模块：小接口、深实现。

设计原则:
- 适配器不需要知道消息如何被处理，只需收发
- 所有平台差异封装在具体适配器中
- ChannelManager 负责生命周期和路由
"""

from neurova.core.logger import get_logger
from neurova.channels.voice_egress import VOICE_OUT_NONE
from neurova.channels.models import ContentType, MessageChannel, UnifiedMessage
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import asyncio
import time
from typing import Any, Callable, Coroutine, Dict, Optional

logger = get_logger(__name__)


async def sendViaUnified(
    adapter: Any,
    chatId: str,
    content: str,
    messageType: str,
    channel: MessageChannel,
    idPrefix: str,
    **kwargs: Any,
) -> Optional[str]:
    """Gen2 基类签名 `send_message` 的共用实现（平台差异只剩枚举与 id 前缀）。

    discord 与 qqbot 曾各抄一份同函数（重复实现棘轮 0.95），平台差异只有
    `MessageChannel` 与本地 id 前缀两个参数；提取到这里后两处都只剩一行委托。
    同步 `_send_unified` 含 requests HTTP，必须下沉线程，不然阻塞事件循环（P1-16）。
    """
    try:
        contentType = ContentType(messageType)
    except ValueError:
        logger.warning("未知 message_type=%s，按 text 发送", messageType)
        contentType = ContentType.TEXT

    messageId = str(kwargs.pop("message_id", "") or f"{idPrefix}_{int(time.time())}")
    return await asyncio.to_thread(
        adapter._send_unified,
        UnifiedMessage(
            message_id=messageId,
            channel=channel,
            content_type=contentType,
            content=content,
            user_id=str(kwargs.pop("user_id", "") or ""),
            chat_id=chatId,
            metadata=kwargs or None,
        ),
    )

# ============================================================
# 数据模型
# ============================================================


class ChannelEventType(str, Enum):
    """渠道事件类型"""

    MESSAGE_RECEIVED = "message_received"
    MESSAGE_SENT = "message_sent"
    BOT_CONNECTED = "bot_connected"
    BOT_DISCONNECTED = "bot_disconnected"
    BOT_ERROR = "bot_error"
    USER_SUBSCRIBED = "user_subscribed"
    USER_UNSUBSCRIBED = "user_unsubscribed"
    # 群成员变更（各渠道"机器人被移出群/入群"事件归一，供会话归档等）
    CHAT_BOT_ADDED = "chat_bot_added"
    CHAT_BOT_REMOVED = "chat_bot_removed"
    # 人工接管（有该原生事件的渠道适配器 emit；无事件的渠道不伪造）
    HUMAN_TAKEOVER_STARTED = "human_takeover_started"
    HUMAN_TAKEOVER_ENDED = "human_takeover_ended"


@dataclass
class ChannelConfig:
    """渠道配置"""

    channel_type: str  # feishu / dingtalk / wecom
    enabled: bool = True
    app_id: str = ""
    app_secret: str = ""
    # Webhook 模式
    webhook_url: str = ""
    webhook_token: str = ""
    # Stream 模式（长连接）
    use_stream: bool = True
    # 加密
    encrypt_key: str = ""
    verification_token: str = ""
    # 自定义
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "channel_type": self.channel_type,
            "enabled": self.enabled,
            "app_id": self.app_id,
            "app_secret": "***" if self.app_secret else "",
            "webhook_url": self.webhook_url,
            "use_stream": self.use_stream,
            "extra": self.extra,
        }


@dataclass
class ChannelMessage:
    """渠道消息 - 跨平台统一消息格式"""

    channel_type: str  # feishu / dingtalk / wecom
    message_id: str  # 平台消息 ID
    sender_id: str  # 发送者 ID
    sender_name: str  # 发送者名称
    content: str  # 消息文本内容
    message_type: str = "text"  # text / image / file / ...
    chat_id: str = ""  # 会话 ID（群聊/私聊）
    chat_type: str = "p2p"  # p2p / group
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    raw_event: Dict[str, Any] = field(default_factory=dict)  # 原始事件
    metadata: Dict[str, Any] = field(default_factory=dict)  # 附加元数据

    # 仅在本次分发中标记正文已送达，不进入 asdict 序列化的入站队列载荷。
    replyStreamed = False
    # 本轮最终回复已由 ChatPipeline 广播到 Session Sync，回发分片不再逐片重复广播。
    replyFinalSynced = False


# 事件回调类型
ChannelEventCallback = Callable[[ChannelEventType, ChannelMessage], Coroutine[Any, Any, None]]


class ChannelTurnError(RuntimeError):
    """渠道回合执行失败（已进入 agent 回合）。

    重投会重复调用 agent（同一消息多次送进模型）——入站队列据此不重试，
    直接进 dead-letter 供人工 requeue。
    """

    retryable = False

# ============================================================
# 适配器基类
# ============================================================


class ChannelAdapter(ABC):
    """
    渠道适配器抽象基类

    每个具体适配器（飞书、钉钉、企业微信）需要实现:
    - connect(): 建立连接（Stream 模式建立 WebSocket，Webhook 模式注册）
    - disconnect(): 断开连接
    - send_message(): 发送消息到平台
    - is_connected(): 检查连接状态

    这是一个深度接口:
    - 调用者只需知道 connect / disconnect / send_message
    - 具体实现处理协议差异、重连、认证等复杂逻辑
    """

    # 语音出站能力（形态唯一定义处：`neurova/channels/voice_egress.py`）。
    # 默认 none＝该渠道收不了音频 ⇒ 只回文本，并在日志里点名语音被丢弃（不静默）。
    # 置为 audio_file / voice_bubble 就必须真实现出口——由
    # tests/unit/channels/test_channelVoiceEgress.py 按 AST 反查"声明即已实现"。
    voiceOutMode: str = VOICE_OUT_NONE

    # 出站流式能力（两个能力位语义不同，勿混为一谈）：
    # - streamOutSupported：支持出站流式，允许按增量消息逐段发送（走默认
    #   send_stream_chunk → send_message；写入多条新消息，不是编辑同一条）；
    # - streamEdits：平台有原生消息编辑能力，且适配器在 send_message 内真编辑
    #   同一条消息（消费 stream_id/stream_final）。仅当真能原生编辑才置 True。
    # 仅置 streamOutSupported 的适配器＝增量消息，不是原生编辑。
    streamOutSupported: bool = False
    streamEdits: bool = False
    streamEndMarker: bool = False
    streamMinInterval: float = 0.0
    streamPreviewLimit: int = 0  # 0 表示不限制预览次数

    # 平台是否提供原生的“人工接管开始/结束”事件。默认 False＝不支持，
    # 能力位只由真能解析该平台事件、并在适配器内 `_emit_event` 的适配器置 True；
    # 没有原生事件的渠道不伪造（质量账里缺事件＝未观测，不是“无人接管”）。
    humanTakeoverEvents: bool = False
    #: False 时的原因，随渠道状态读数原样报出；支持时为空串。
    humanTakeoverReason: str = "unsupported:no_native_event"

    #: 入站接收链是否真正接到事件回调。传输鉴权成功不等于渠道端到端可用。
    inboundSupported: bool = True
    inboundReason: str = ""

    def __init__(self, config: ChannelConfig):
        self.config = config
        self._connected = False
        self._event_callback: Optional[ChannelEventCallback] = None

    @property
    def channel_type(self) -> str:
        return self.config.channel_type

    @property
    def is_connected(self) -> bool:
        return self._connected

    def connectionStatus(self) -> Dict[str, Any]:
        """区分传输连接与端到端可用，未接入入站链时绝不报 connected。"""
        transportConnected = bool(self._connected)
        inboundSupported = bool(self.inboundSupported)
        return {
            "transport_connected": transportConnected,
            "connected": transportConnected and inboundSupported,
            "status": (
                "not_supported" if not inboundSupported
                else "connected" if transportConnected
                else "disconnected"
            ),
            "inbound_supported": inboundSupported,
            "inbound_reason": str(self.inboundReason or ""),
        }

    def set_event_callback(self, callback: ChannelEventCallback):
        """设置事件回调 - 收到消息时调用"""
        self._event_callback = callback

    @abstractmethod
    async def connect(self) -> bool:
        """
        建立与平台的连接

        返回:
            bool: 连接是否成功
        """
        ...

    @abstractmethod
    async def disconnect(self):
        """断开连接并清理资源"""
        ...

    @abstractmethod
    async def send_message(
        self,
        chat_id: str,
        content: str,
        message_type: str = "text",
        **kwargs,
    ) -> Optional[str]:
        """
        发送消息到平台

        参数:
            chat_id: 会话 ID
            content: 消息内容
            message_type: 消息类型 (text, image, file, interactive)
            **kwargs: 平台特有参数

        返回:
            str: 发送成功时返回消息 ID，失败返回 None
        """
        ...

    async def send_stream_chunk(
        self,
        chat_id: str,
        content: str,
        message_type: str = "text",
        **kwargs: Any,
    ) -> Optional[str]:
        """发送一段出站流式正文。

        平台没有原生消息编辑接口时，增量片段作为普通消息逐段发送。需要
        原生更新的适配器可在自身实现同名方法，并消费 stream_id、stream_sequence
        与 stream_final 标记。
        """
        return await self.send_message(chat_id, content, message_type, **kwargs)

    async def health_check(self) -> Dict[str, Any]:
        """
        健康检查

        返回:
            Dict: 包含 connected, channel_type, last_error 等
        """
        return {
            **self.connectionStatus(),
            "channel_type": self.channel_type,
            "enabled": self.config.enabled,
            "human_takeover_events": self.humanTakeoverEvents,
            "human_takeover_reason": self.humanTakeoverReason,
        }

    async def _emit_event(self, event_type: ChannelEventType, message: ChannelMessage):
        """触发事件回调——回调失败如实上抛，不吞成一行日志（CHAN-06）。

        此前这里 catch-all 后只记日志：分发失败在适配器侧看起来"事件已处理"。
        入站队列的 nack 仍在 manager 内部完成；这里保住的是失败的可观测性与
        调用方可处置性（webhook 可返回非 2xx 让平台重投）。
        """
        if self._event_callback:
            try:
                await self._event_callback(event_type, message)
            except Exception as e:
                logger.exception("Event callback error for %s: %s", self.channel_type, e)
                raise

    def get_channel_config(self) -> Dict[str, Any]:
        """获取渠道配置"""
        return {
            "channel_type": self.channel_type,
            "enabled": self.config.enabled,
            "app_id": self.config.app_id,
            "app_secret": "***" if self.config.app_secret else "",
            "webhook_url": self.config.webhook_url,
            "use_stream": self.config.use_stream,
            "extra": self.config.extra,
        }

    def update_config(self, updates: Dict[str, Any]):
        """更新渠道配置"""
        for key, value in updates.items():
            if hasattr(self.config, key):
                setattr(self.config, key, value)
            elif key in self.config.extra:
                self.config.extra[key] = value
            else:
                self.config.extra[key] = value

    def _make_message(
        self,
        message_id: str,
        sender_id: str,
        sender_name: str,
        content: str,
        chat_id: str,
        chat_type: str = "p2p",
        message_type: str = "text",
        raw_event: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ChannelMessage:
        """构造统一消息对象

        P1-12 断点③: 补 metadata 透传——feishu 语音下载的字节经
        metadata.audio_bytes 送达 voice_precheck；不传时行为不变。
        """
        return ChannelMessage(
            channel_type=self.channel_type,
            message_id=message_id,
            sender_id=sender_id,
            sender_name=sender_name,
            content=content,
            message_type=message_type,
            chat_id=chat_id,
            chat_type=chat_type,
            raw_event=raw_event or {},
            metadata=metadata or {},
        )
