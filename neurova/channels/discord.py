"""
Discord 消息渠道适配器

API 文档: https://discord.com/developers/docs/intro
"""

import asyncio
import json
import logging
import threading
import time
from datetime import datetime
from typing import Any, Dict, Optional

try:
    import requests

    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

from neurova.channels import ChannelAdapter, ChannelConfig, ContentType, MessageChannel, UnifiedMessage
from neurova.channels.access_policy import chatAccessDecision, normalizeWhitelist, truthySetting
from neurova.channels.voice_egress import VOICE_OUT_VOICE_BUBBLE


class DiscordAdapter(ChannelAdapter):
    """
    Discord 消息渠道适配器

    支持:
    - Discord 服务器消息收发
    - 私聊消息处理
    - Webhook 回调处理
    - 代理配置
    """

    API_BASE = "https://discord.com/api/v10"
    # 语音出站：原生语音消息（IS_VOICE_MESSAGE flag + 单音频附件 + duration_secs/waveform）。
    voiceOutMode: str = VOICE_OUT_VOICE_BUBBLE
    inboundSupported = False
    inboundReason = "not_supported:discord_inbound_not_wired"

    @property
    def channel(self) -> MessageChannel:
        return MessageChannel.DISCORD

    def __init__(self):
        # BUG AUDIT C-04: 此前未调用 super().__init__(config)，导致 self.config
        # 不存在，访问 adapter.channel_type / adapter.config.enabled 时
        # AttributeError。基类 ChannelAdapter.__init__ 接收 ChannelConfig。
        super().__init__(ChannelConfig(channel_type="discord"))
        # 基础认证信息
        self.bot_token = ""

        # 配置选项
        self.bot_prefix = "kingsa"
        self.show_tool_messages = True
        self.show_thinking = True

        # 代理配置
        self.http_proxy = ""
        self.http_proxy_auth = ""
        self._proxies = None

        # 消息策略
        self.receive_bot_messages = False  # 是否接收其他机器人的消息
        self.private_chat_strategy = "open"  # open/closed/whitelist
        self.group_chat_strategy = "open"  # open/closed/whitelist
        self.require_mention = False
        self.whitelist_users = []

        # 内部状态
        self._initialized = False
        self.session = None
        self._auth_lock = threading.Lock()  # BUG-43: 认证锁

    def _setup_proxy(self):
        """设置 HTTP 代理"""
        if not self.http_proxy:
            self._proxies = None
            return

        proxies = {
            "http": self.http_proxy,
            "https": self.http_proxy,
        }

        if self.http_proxy_auth:
            # 将认证信息加入 URL
            parts = self.http_proxy.split("://", 1)
            if len(parts) == 2:
                protocol, url = parts
                self._proxies = {
                    "http": f"{protocol}://{self.http_proxy_auth}@{url}",
                    "https": f"{protocol}://{self.http_proxy_auth}@{url}",
                }
        else:
            self._proxies = proxies

    def authenticate(self, config: Dict[str, str]) -> bool:
        """
        认证Discord Bot

        参数:
        config: {
            "bot_token": "Bot Token",
            "bot_prefix": "机器人前缀",
            "show_tool_messages": "true/false",
            "show_thinking": "true/false",
            "http_proxy": "HTTP代理地址",
            "http_proxy_auth": "HTTP代理认证 (user:password)",
            "receive_bot_messages": "true/false",
            "private_chat_strategy": "open/closed/whitelist",
            "group_chat_strategy": "open/closed/whitelist",
            "require_mention": "true/false",
            "whitelist_users": "用户ID列表 (逗号分隔)",
        }
        """
        self.bot_token = config.get("bot_token", "")

        if not self.bot_token:
            logging.error("Discord认证失败: bot_token 不能为空")
            return False

        # 配置选项
        self.bot_prefix = config.get("bot_prefix", "kingsa")
        self.show_tool_messages = truthySetting(config.get("show_tool_messages"), True)
        self.show_thinking = truthySetting(config.get("show_thinking"), True)

        # 代理配置
        self.http_proxy = config.get("http_proxy", "")
        self.http_proxy_auth = config.get("http_proxy_auth", "")
        self._setup_proxy()

        # 消息策略
        self.receive_bot_messages = truthySetting(config.get("receive_bot_messages"), False)
        self.private_chat_strategy = config.get("private_chat_strategy", "open")
        self.group_chat_strategy = config.get("group_chat_strategy", "open")
        self.require_mention = truthySetting(config.get("require_mention"), False)

        self.whitelist_users = sorted(normalizeWhitelist(config.get("whitelist_users")))

        # 创建会话
        if REQUESTS_AVAILABLE:
            self.session = requests.Session()
            if self._proxies:
                self.session.proxies.update(self._proxies)

        return self._verify_token()

    def _verify_token(self) -> bool:
        """验证 Bot Token 是否有效"""
        if not REQUESTS_AVAILABLE:
            logging.warning("Discord 无法校验 Token: requests 未安装，认证结果不可知")
            return False

        try:
            url = f"{self.API_BASE}/users/@me"
            headers = {
                "Authorization": f"Bot {self.bot_token}",
                "User-Agent": "DiscordBot (https://github.com/neurova, 1.0)",
            }

            resp = self.session.get(url, headers=headers, timeout=10)
            data = resp.json()

            if resp.status_code == 200:
                logging.info(
                    f"Discord认证成功 - 用户: {data.get('username', 'Unknown')}#{data.get('discriminator', '0000')}"
                )
                self._initialized = True
                return True
            else:
                logging.error("Discord认证失败: %s", data)
                return False
        except Exception as e:
            logging.error("Discord认证异常: %s", e)
            return False

    def _ensure_authenticated(self) -> bool:
        """确保已认证 (BUG-43: 添加锁防止并发重复认证)"""
        if not self._initialized:
            with self._auth_lock:
                if not self._initialized:  # 双重检查
                    return self._verify_token()
        return True

    async def connect(self) -> bool:
        """Gen2 契约：建立连接——走真实 _verify_token 网关校验路径。

        bot_token 未配置（authenticate 未通过）时诚实失败；HTTP 往返经
        to_thread 下沉工作线程，不阻塞事件循环。
        """
        if not self.bot_token:
            logging.error("Discord connect 失败: bot_token 未配置（先 authenticate）")
            return False
        ok = await asyncio.to_thread(self._verify_token)
        self._connected = ok
        return ok

    async def disconnect(self):
        """Gen2 契约：断开连接并清理会话资源"""
        self._connected = False
        self._initialized = False
        if self.session is not None:
            self.session.close()
            self.session = None
        logging.info("Discord adapter disconnected")

    async def send_message(
        self,
        chat_id: str,
        content: str,
        message_type: str = "text",
        **kwargs,
    ) -> Optional[str]:
        """Gen2 契约：基类签名发送（manager 按 base.py 契约直连）。

        信封组装与线程下沉收口在 `channels.base.sendViaUnified`（与 qqbot 同源）；
        平台差异只剩渠道枚举与本地点 id 前缀。
        """
        from neurova.channels.base import sendViaUnified

        if message_type == "voice":
            return await self._send_voice_message(chat_id, str(kwargs.get("file_path") or ""))
        return await sendViaUnified(
            self, chat_id, content, message_type, MessageChannel.DISCORD, "discord", **kwargs
        )

    async def _send_voice_message(self, chat_id: str, file_path: str) -> Optional[str]:
        """Discord 原生语音消息：OGG/OPUS(48kHz) 附件 + IS_VOICE_MESSAGE flag。

        官方契约：flags 置 1<<13；attachments 请求体带 duration_secs 与 waveform
        （base64，≤256 字节采样点）；multipart 以 files[0] 传音频、payload_json 传
        元数据。任一步失败返回 None 并点名，不装成功。
        """
        import base64
        import os
        import tempfile

        from neurova.core.ffmpeg import audioWaveform, encodeVoiceOpus

        if not REQUESTS_AVAILABLE:
            logging.warning("Discord 语音未发送: requests 未安装")
            return None
        if not file_path or not os.path.isfile(file_path):
            logging.error("Discord 语音出站：音频文件不在位（%r）", file_path)
            return None
        if not await asyncio.to_thread(self._ensure_authenticated):
            return None
        fd, opusPath = tempfile.mkstemp(suffix=".ogg", prefix="neurova_dc_voice_")
        os.close(fd)
        try:
            ok, err, durationMs = await asyncio.to_thread(
                encodeVoiceOpus, file_path, opusPath, sampleRate=48000
            )
            if not ok:
                logging.warning("Discord 语音转码失败（%s）: %s", os.path.basename(file_path), err)
                return None
            waveform = await asyncio.to_thread(audioWaveform, file_path)
            if not waveform:
                logging.warning("Discord 语音 waveform 生成失败（%s）", os.path.basename(file_path))
                return None
            with open(opusPath, "rb") as f:
                audioBytes = f.read()
            payload = {
                "flags": 1 << 13,
                "attachments": [{
                    "id": 0,
                    "filename": "voice-message.ogg",
                    "duration_secs": round(durationMs / 1000.0, 3),
                    "waveform": base64.b64encode(waveform).decode("ascii"),
                }],
            }
            url = f"{self.API_BASE}/channels/{chat_id}/messages"
            headers = {
                "Authorization": f"Bot {self.bot_token}",
                "User-Agent": "DiscordBot (https://github.com/neurova, 1.0)",
            }

            def _post():
                callKwargs = {
                    "headers": headers,
                    "data": {"payload_json": json.dumps(payload)},
                    "files": {"files[0]": ("voice-message.ogg", audioBytes, "audio/ogg")},
                    "timeout": 60,
                }
                if self._proxies:
                    callKwargs["proxies"] = self._proxies
                return requests.post(url, **callKwargs)

            resp = await asyncio.to_thread(_post)
            if resp.status_code not in (200, 201):
                logging.error("Discord 语音发送失败 HTTP %s: %s", resp.status_code,
                              getattr(resp, "text", "")[:200])
                return None
            try:
                data = resp.json()
            except Exception:  # noqa: BLE001
                data = {}
            mid = str(data.get("id") or "")
            if not mid:
                logging.warning("Discord 语音发送响应缺消息 id，按本地 id 记账")
                mid = f"discord_voice_{int(time.time() * 1000)}"
            logging.info("Discord 语音已发送: %s", mid)
            return mid
        except Exception as e:  # noqa: BLE001
            logging.exception("Discord 语音发送异常: %s", e)
            return None
        finally:
            try:
                os.unlink(opusPath)
            except OSError:
                pass

    def _send_unified(self, message: UnifiedMessage) -> Optional[str]:
        """发送Discord消息（UnifiedMessage 路径，供基类签名 send_message 委托）

        任务3（台账 2026-09-11 渠道域收尾）：返回 Optional[str]——成功返回
        Discord 响应体的平台真实消息 ID（`id` 雪花字段；响应缺失时回落
        message.message_id 本地生成），失败返回 None。非空 str 为真、None 为假，
        与原 bool 契约的真值语义兼容。
        """
        if not self._ensure_authenticated():
            return None

        if not REQUESTS_AVAILABLE:
            logging.warning("Discord 消息未发出: requests 未安装")
            return None

        try:
            # 根据chat_id判断是私聊还是频道消息
            # Discord中私聊是DM channel，频道消息是Guild channel
            url = f"{self.API_BASE}/channels/{message.chat_id}/messages"

            headers = {
                "Authorization": f"Bot {self.bot_token}",
                "Content-Type": "application/json",
                "User-Agent": "DiscordBot (https://github.com/neurova, 1.0)",
            }

            payload = {
                "content": message.content,
            }

            # 如果是回复消息，携带消息引用
            if hasattr(message, "reply_to_message_id"):
                payload["message_reference"] = {"message_id": message.reply_to_message_id}

            resp = self.session.post(url, headers=headers, json=payload, timeout=10)

            if resp.status_code in [200, 202]:
                try:
                    platform_id = str(resp.json().get("id") or "")
                except Exception:
                    platform_id = ""  # 响应体缺失/非 JSON：回落本地生成 id
                return platform_id or message.message_id
            else:
                data = resp.json()
                logging.error("Discord消息发送失败: %s", data)
                return None
        except requests.exceptions.Timeout as e:
            logging.error("Discord消息发送超时: %s", e)
            return None
        except requests.exceptions.RequestException as e:
            logging.error("Discord消息发送请求异常: %s", e)
            return None
        except Exception as e:
            logging.error("Discord消息发送异常: %s", e)
            return None

    def parse_raw_message(self, raw_data: Any) -> UnifiedMessage:
        """
        解析Discord原始消息

        Discord消息格式:
        {
            "id": "消息ID",
            "channel_id": "频道ID",
            "author": {
                "id": "用户ID",
                "username": "用户名",
                "discriminator": "用户标识符",
                "bot": false,
                "system": false
            },
            "content": "消息内容",
            "timestamp": "ISO8601时间戳",
            "mentions": [{"id": "用户ID", ...}],
            "mention_everyone": false,
            "mention_roles": [],
            "pinned": false,
            "type": 0
        }
        """
        if isinstance(raw_data, str):
            try:
                raw_data = json.loads(raw_data)
            except json.JSONDecodeError:
                logging.error("解析Discord消息失败: 无效JSON格式")
                return None

        # 提取消息信息
        message_id = raw_data.get("id", str(int(time.time())))
        channel_id = raw_data.get("channel_id", "")
        content = raw_data.get("content", "")
        timestamp_str = raw_data.get("timestamp", "")
        author = raw_data.get("author", {})
        user_id = author.get("id", "")
        username = author.get("username", "")
        discriminator = author.get("discriminator", "0000")
        is_bot = author.get("bot", False)

        # 解析时间戳
        timestamp = None
        if timestamp_str:
            try:
                # Discord使用ISO 8601格式
                timestamp = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
            except ValueError:
                timestamp = datetime.now()

        # 检查是否为机器人消息 (如果配置不允许接收)
        if is_bot and not self.receive_bot_messages:
            logging.debug("忽略其他机器人消息")
            return None

        # 检查是否需要 @提及
        # Discord中 @机器人通常是 <@机器人ID> 或 <@!机器人ID>
        if self.require_mention:
            bot_mentioned = False
            if f"<@{self.bot_token.split('.')[0]}>" in content or f"<@!{self.bot_token.split('.')[0]}>" in content:
                bot_mentioned = True

            if not bot_mentioned:
                logging.debug("消息未@机器人，忽略")
                return None

        # 判断是私聊还是群聊
        # Discord中私聊的channel_id通常对应DM channel，而频道消息的channel_id对应Guild channel
        is_dm = raw_data.get("type", 0) == 1  # DM channel type is 1

        # 检查私聊/群聊策略（判定单源与路由层同一份；未知策略一律拒绝）
        accessCfg = {
            "private_chat_strategy": self.private_chat_strategy,
            "group_chat_strategy": self.group_chat_strategy,
            "whitelist_users": self.whitelist_users,
        }
        allowed, denyReason = chatAccessDecision("p2p" if is_dm else "group", accessCfg, user_id)
        if not allowed:
            logging.debug("渠道准入拒绝（%s），忽略消息", denyReason)
            return None

        return UnifiedMessage(
            message_id=message_id,
            channel=MessageChannel.DISCORD,
            chat_id=channel_id,  # 使用频道ID作为chat_id
            user_id=user_id,
            agent_id="",
            content=content,
            content_type=ContentType.TEXT,
            timestamp=timestamp,
            global_user_id=f"discord:{user_id}",  # 生成全局用户ID
            session_id=f"discord:{channel_id}:{user_id}",  # 生成会话ID
            raw_message=raw_data,
            metadata={
                "username": f"{username}#{discriminator}",
                "is_bot": is_bot,
                "channel_id": channel_id,
                "guild_id": raw_data.get("guild_id"),  # 可能为空（私聊）
                "mentions": [m.get("id") for m in raw_data.get("mentions", [])],
                "mention_everyone": raw_data.get("mention_everyone", False),
                "message_type": raw_data.get("type", 0),
            },
        )

    def get_channel_config(self) -> Dict[str, Any]:
        return {
            "channel": self.channel.value,
            "bot_prefix": self.bot_prefix,
            "show_tool_messages": self.show_tool_messages,
            "show_thinking": self.show_thinking,
            "http_proxy": self.http_proxy,
            "http_proxy_auth": self.http_proxy_auth,
            "receive_bot_messages": self.receive_bot_messages,
            "private_chat_strategy": self.private_chat_strategy,
            "group_chat_strategy": self.group_chat_strategy,
            "require_mention": self.require_mention,
            "whitelist_users": self.whitelist_users,
            "authenticated": self._initialized,
        }

    def should_process_message(self, raw_data: Dict) -> bool:
        """
        判断是否应该处理消息 (策略检查)
        """
        if isinstance(raw_data, str):
            try:
                raw_data = json.loads(raw_data)
            except json.JSONDecodeError:
                return False

        author = raw_data.get("author", {})
        user_id = author.get("id", "")
        is_bot = author.get("bot", False)

        # 检查是否为机器人消息
        if is_bot and not self.receive_bot_messages:
            return False

        # 检查是否需要 @提及
        if self.require_mention:
            content = raw_data.get("content", "")
            bot_id = self.bot_token.split(".")[0]  # 从token中提取bot id
            bot_mentioned = f"<@{bot_id}>" in content or f"<@!{bot_id}>" in content
            if not bot_mentioned:
                return False

        # 判断是私聊还是群聊
        is_dm = raw_data.get("type", 0) == 1

        # 检查私聊/群聊策略（判定单源与路由层同一份；未知策略一律拒绝）
        accessCfg = {
            "private_chat_strategy": self.private_chat_strategy,
            "group_chat_strategy": self.group_chat_strategy,
            "whitelist_users": self.whitelist_users,
        }
        allowed, denyReason = chatAccessDecision("p2p" if is_dm else "group", accessCfg, user_id)
        if not allowed:
            logging.debug("渠道准入拒绝（%s），忽略消息", denyReason)
            return False

        return True


def create_discord_adapter(bot_token: str = "", extra: Optional[Dict[str, Any]] = None) -> DiscordAdapter:
    """创建Discord适配器

    extra（CHAN-03）：公共渠道配置（私聊/群聊策略、require_mention、白名单等）
    与凭据同路进 authenticate；此前工厂只收 bot_token，UI 写入的策略在创建时
    被丢弃，路由层按默认 open 放行。
    """
    adapter = DiscordAdapter()
    if bot_token:
        adapter.authenticate({**(extra or {}), "bot_token": bot_token})
    return adapter
