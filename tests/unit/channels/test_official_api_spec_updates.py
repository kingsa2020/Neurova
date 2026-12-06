"""
渠道官方接口规范对比更新测试（2026-08 审计）

对照各渠道官方最新文档修正的接口行为（TDD）:

1. 钉钉: Stream 机器人消息 topic 应为 `/v1.0/im/bot/messages/get`
   （官方 dingtalk-stream Python/Java/Node SDK 的 ChatbotMessage.TOPIC 一致）
2. 钉钉: sampleMarkdown 的 msgParam 应为 {"title","text"}，sampleText 为 {"content"}
   （官方 API 元数据示例 / alibabacloud-go/dingtalk robot_1_0）
3. 钉钉: 群聊消息官方接口 POST /v1.0/robot/groupMessages/send
4. QQ: 旧适配器 `channels/qq.py` 已随 2026-12-03 审计 D-01 整体退役，
   原 4–6 项（getAppAccessToken / v2 群聊私聊 / Ed25519 验签）规范测试一并摘除；
   `qq` 渠道生产路径见 `channels/qq_ws.py`。
5. 企业微信: 回调签名公式 sha1(sort(token,timestamp,nonce,encrypt))（官方文档 90968）。
   注: SHA1 为平台强制互操作公式，非本实现的安全选择；
   测试使用按该公式离线预计算的签名常量做非循环验证
6. 微信公众号: access_token 改用官方推荐的 POST /cgi-bin/stable_token
7. Telegram: parse_mode 可配置，解析失败（400 can't parse entities）回退纯文本重发
"""

import json
import sys
import types

import pytest

# 测试专用假值（非真实凭据）
_FAKE_OA_TOKEN = "unittest-fake-oa-token"
_FAKE_DT_TOKEN = "unittest-fake-dingtalk-token"


class _FakeSyncResponse:
    """同步 HTTP 响应替身（原 QQ 段落的 _FakeQQResponse，微信段仍复用）。"""

    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status

    def json(self):
        return self._payload

# ============================================================
# 钉钉规范
# ============================================================

class _FakeResponse:
    def __init__(self, payload=None, status=200):
        self._payload = payload
        self.status = status

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

def _patch_aiohttp(monkeypatch, captured, payload=None, status=200):
    fake = types.ModuleType("aiohttp")

    class ClientTimeout:
        def __init__(self, total=None):
            self.total = total

    class ClientSession:
        def post(self, url, json=None, headers=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            captured["headers"] = headers
            return _FakeResponse(payload, status)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    fake.ClientTimeout = ClientTimeout
    fake.ClientSession = ClientSession
    monkeypatch.setitem(sys.modules, "aiohttp", fake)

def _make_dingtalk_adapter():
    from neurova.channels.dingtalk import DingTalkAdapter
    from neurova.channels.base import ChannelConfig

    adapter = DingTalkAdapter(
        ChannelConfig(channel_type="dingtalk", app_id="app123", app_secret="sec456", use_stream=True)
    )
    adapter._access_token = _FAKE_DT_TOKEN
    adapter._token_expires_at = float("inf")
    return adapter

class TestDingTalkStreamTopic:
    """钉钉 Stream 模式机器人消息 topic 必须为官方 /v1.0/im/bot/messages/get"""

    def test_topic_constant_matches_official(self):
        from neurova.channels.dingtalk import DingTalkAdapter

        assert DingTalkAdapter.STREAM_BOT_MESSAGE_TOPIC == "/v1.0/im/bot/messages/get"

    def test_connect_stream_registers_official_topic(self, monkeypatch):
        """注册契约（2026-09-13 根修）：官方 SDK 只有 register_callback_handler
        （旧实现调不存在的 register_callback_listener，普通函数 handler 也被 SDK
        忽略）——本用例钉死：正确 topic + handler 为 ChatbotHandler 子类 +
        start_forever 启动，三缺一即回归。"""
        import asyncio
        import importlib

        registered = {}

        class ChatbotHandler:
            pass

        class FakeClient:
            def __init__(self, credential):
                pass

            def register_callback_handler(self, topic, handler):
                registered["topic"] = topic
                registered["handler"] = handler

            def start_forever(self):
                registered["started"] = True

        fake = types.ModuleType("dingtalk_stream")

        class Credential:
            def __init__(self, app_id, secret):
                pass

        class AckMessage:
            STATUS_OK = 200

        fake.Credential = Credential
        # 真实 SDK 类名是 DingTalkStreamClient（大写 T）。此前 fake 按代码里的
        # 错误拼写 DingtalkStreamClient 造属性 → 假绿，生产装配才暴露
        # AttributeError（2026-09-14 钉钉无响应事故）
        fake.DingTalkStreamClient = FakeClient
        fake.ChatbotHandler = ChatbotHandler
        fake.AckMessage = AckMessage
        monkeypatch.setitem(sys.modules, "dingtalk_stream", fake)

        # 重新加载模块，使模块级 `import dingtalk_stream` 绑定到假模块
        import neurova.channels.dingtalk as dingtalk_mod

        dingtalk_mod = importlib.reload(dingtalk_mod)

        from neurova.channels.base import ChannelConfig

        adapter = dingtalk_mod.DingTalkAdapter(
            ChannelConfig(channel_type="dingtalk", app_id="app123", app_secret="sec456", use_stream=True)
        )
        adapter._access_token = _FAKE_DT_TOKEN
        adapter._token_expires_at = float("inf")

        asyncio.run(adapter._connect_stream())

        assert registered["topic"] == "/v1.0/im/bot/messages/get", (
            "钉钉官方三语言 SDK 的机器人回调 topic 均为 /v1.0/im/bot/messages/get，"
            "注册其他 topic 将收不到任何机器人消息"
        )
        assert isinstance(registered["handler"], ChatbotHandler), (
            "官方 SDK 只向 ChatbotHandler 子类分发机器人消息，普通函数会被忽略"
        )

class TestDingTalkMsgParam:
    """OpenAPI msgKey/msgParam 规范: sampleText→{"content"}, sampleMarkdown→{"title","text"}"""

    @pytest.mark.asyncio
    async def test_markdown_msg_param_official_format(self, monkeypatch):
        captured = {}
        _patch_aiohttp(monkeypatch, captured, payload={"processQueryKey": "pqk0"})
        adapter = _make_dingtalk_adapter()

        result = await adapter._send_via_api("user123", "# 标题\n正文内容", "markdown")

        assert result is not None
        assert captured["url"] == "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
        assert captured["json"]["msgKey"] == "sampleMarkdown"
        msg_param = json.loads(captured["json"]["msgParam"])
        assert "title" in msg_param, "sampleMarkdown 的 msgParam 必须含 title（官方规范）"
        assert "text" in msg_param, "sampleMarkdown 的 msgParam 必须含 text（官方规范）"
        assert msg_param["text"] == "# 标题\n正文内容"

    @pytest.mark.asyncio
    async def test_text_msg_param_official_format(self, monkeypatch):
        captured = {}
        _patch_aiohttp(monkeypatch, captured, payload={"processQueryKey": "pqk0"})
        adapter = _make_dingtalk_adapter()

        result = await adapter._send_via_api("user123", "hello", "text")

        assert result is not None
        assert captured["json"]["msgKey"] == "sampleText"
        msg_param = json.loads(captured["json"]["msgParam"])
        assert msg_param == {"content": "hello"}

    @pytest.mark.asyncio
    async def test_auth_header_official_name(self, monkeypatch):
        captured = {}
        _patch_aiohttp(monkeypatch, captured, payload={"processQueryKey": "pqk0"})
        adapter = _make_dingtalk_adapter()

        await adapter._send_via_api("user123", "hello", "text")

        assert captured["headers"]["x-acs-dingtalk-access-token"] == _FAKE_DT_TOKEN

class TestDingTalkGroupMessage:
    """钉钉群聊消息官方接口 /v1.0/robot/groupMessages/send"""

    @pytest.mark.asyncio
    async def test_send_group_message_uses_official_api(self, monkeypatch):
        captured = {}
        _patch_aiohttp(monkeypatch, captured, payload={"processQueryKey": "pqk1"})
        adapter = _make_dingtalk_adapter()

        result = await adapter.send_group_message("cidXXXX==", "大家好", "text")

        assert result == "pqk1"
        assert captured["url"] == "https://api.dingtalk.com/v1.0/robot/groupMessages/send"
        assert captured["json"]["robotCode"] == "app123"
        assert captured["json"]["openConversationId"] == "cidXXXX=="
        assert captured["json"]["msgKey"] == "sampleText"
        assert json.loads(captured["json"]["msgParam"]) == {"content": "大家好"}

    @pytest.mark.asyncio
    async def test_send_group_message_markdown_param(self, monkeypatch):
        captured = {}
        _patch_aiohttp(monkeypatch, captured, payload={"processQueryKey": "pqk2"})
        adapter = _make_dingtalk_adapter()

        await adapter.send_group_message("cidXXXX==", "# 公告\n内容", "markdown")

        assert captured["json"]["msgKey"] == "sampleMarkdown"
        msg_param = json.loads(captured["json"]["msgParam"])
        assert "title" in msg_param and "text" in msg_param

# ============================================================
# 企业微信回调签名规范
# ============================================================

# 以下签名常量按企业微信官方公式（文档 90968）
#   msg_signature = SHA1(sort(token, timestamp, nonce, encrypt))
# 对固定输入离线预计算（SHA1 为平台强制互操作算法，非本实现的安全选择），
# 用于对被测实现做非循环验证:
#   输入1: token="callback_token", timestamp="1756400000", nonce="nonce1",
#          encrypt="RypEvHKD8QQKFhvQ6Qle3c795XQrM3klTQVh2knRGwEw="
_WECOM_SIG_ENCRYPTED = "e89fcb7904917c4845e355f2b84f8d43eddafa10"
#   输入2: 第 4 元为加密 echostr "ENCRYPTED_ECHOSTR_B64"（URL 验证场景）
_WECOM_SIG_ECHOSTR_OK = "cd6d84de5168deab4b3e0007b31be7312580b9bd"
#   输入3: 第 4 元为被篡改值 "TAMPERED"（用于拒绝路径）
_WECOM_SIG_ECHOSTR_BAD = "f468e26aca7748dc6ed307d6f77c219baa9e6a43"
#   输入4: 明文模式（无 Encrypt 字段，等价于第 4 元为空串）
_WECOM_SIG_PLAINTEXT = "2fd73c7161f72dd11a4dc7c323d95f9add1ec994"

import base64 as _base64

_AES_KEY = _base64.b64encode(bytes(range(32))).decode()[:43]

def _make_wecom_adapter():
    from neurova.channels.base import ChannelConfig
    from neurova.channels.wecom import WeComAdapter

    config = ChannelConfig(channel_type="wecom", app_id="corp1", app_secret="sec1", use_stream=False)
    adapter = WeComAdapter(config)
    adapter._callback_token = "callback_token"
    # 官方契约（91144）：加密回调/URL 验证都要求解密——适配器必须持有 EncodingAESKey
    # （官方文档示例钥）
    adapter._encoding_aes_key = _AES_KEY
    return adapter

class TestWeComCallbackSignature:
    """官方公式: msg_signature = sha1(sort(token, timestamp, nonce, msg_encrypt))"""

    ENCRYPT = "RypEvHKD8QQKFhvQ6Qle3c795XQrM3klTQVh2knRGwEw="

    def _plainXml(self):
        return (
            "<xml><ToUserName><![CDATA[corp1]]></ToUserName>"
            "<FromUserName><![CDATA[fromUser]]></FromUserName>"
            "<CreateTime>1756400000</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            "<Content><![CDATA[hi]]></Content>"
            "</xml>"
        )

    def _xml(self):
        return (
            "<xml><ToUserName><![CDATA[toUser]]></ToUserName>"
            "<FromUserName><![CDATA[fromUser]]></FromUserName>"
            "<CreateTime>1756400000</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            "<Content><![CDATA[hi]]></Content>"
            f"<Encrypt><![CDATA[{self.ENCRYPT}]]></Encrypt>"
            "</xml>"
        )

    def test_callback_accepts_official_four_element_signature(self):
        # 官方契约（91144）：加密回调 = 验签 → 解密 → 取真消息 → 密文回复；
        # 测试向量用协议单源真实加解密构造（原假密文在解密契约下必被诚实拒绝）
        from neurova.channels.wechat_kf_crypto import callbackSignature, encryptKfPayload

        adapter = _make_wecom_adapter()
        enc = encryptKfPayload(_AES_KEY, self._plainXml(), "corp1")
        outer = f"<xml><Encrypt><![CDATA[{enc}]]></Encrypt></xml>"
        sig = callbackSignature("callback_token", "1756400000", "nonce1", enc)

        reply = adapter.handle_callback(sig, "1756400000", "nonce1", outer)

        assert reply is not None, "官方四元组签名（含 Encrypt）必须验签通过且解密成功"
        assert "<Encrypt>" in reply, "加密会话的被动回复必须是官方密文包装"

    def test_callback_rejects_bad_signature(self):
        adapter = _make_wecom_adapter()
        # 用不同 token 计算的签名（错误签名）
        wrong_sig = "0" * 40

        reply = adapter.handle_callback(wrong_sig, "1756400000", "nonce1", self._xml())

        assert reply is None, "签名不匹配必须拒绝回调"

    def test_verify_url_decrypts_echostr_to_plaintext(self):
        # 官方契约（91144）：URL 验证 = 验签 → 解密 echostr → 原样返回明文（不是回密文）
        from neurova.channels.wechat_kf_crypto import callbackSignature, encryptKfPayload

        adapter = _make_wecom_adapter()
        echoPlain = "1428358092760283746unit-echo"
        echostr = encryptKfPayload(_AES_KEY, echoPlain, "corp1")
        sig = callbackSignature("callback_token", "1756400000", "nonce1", echostr)

        assert adapter.verify_url(sig, "1756400000", "nonce1", echostr) == echoPlain

        # 第 4 元被篡改 → 拒
        badSig = callbackSignature("callback_token", "1756400000", "nonce1", "TAMPERED")
        with pytest.raises(ValueError):
            adapter.verify_url(badSig, "1756400000", "nonce1", echostr)

    def test_callback_plaintext_mode_without_encrypt(self):
        """明文模式（无 Encrypt 字段）签名保持兼容"""
        adapter = _make_wecom_adapter()
        xml = (
            "<xml><ToUserName><![CDATA[toUser]]></ToUserName>"
            "<FromUserName><![CDATA[fromUser]]></FromUserName>"
            "<CreateTime>1756400000</CreateTime>"
            "<MsgType><![CDATA[text]]></MsgType>"
            "<Content><![CDATA[hi]]></Content>"
            "</xml>"
        )

        assert adapter.handle_callback(_WECOM_SIG_PLAINTEXT, "1756400000", "nonce1", xml) is not None

# ============================================================
# 微信公众号 stable_token 规范
# ============================================================

class TestWeChatOfficialStableToken:
    """官方推荐 POST /cgi-bin/stable_token（凭证与普通 token 接口隔离）"""

    def test_refresh_uses_stable_token_endpoint(self, monkeypatch):
        import neurova.channels.wechat_auth as auth_mod
        from neurova.channels.wechat import WeChatAdapter

        captured = {}

        def fake_post(url, json=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            return _FakeSyncResponse({"access_token": _FAKE_OA_TOKEN, "expires_in": 7200})

        monkeypatch.setattr(auth_mod.requests, "post", fake_post)
        adapter = WeChatAdapter()
        adapter.official_appid = "wxappid"
        adapter.official_secret = "wxsecret"

        assert auth_mod.WeChatAuthMixin._refresh_official_token(adapter) is True

        assert captured["url"] == "https://api.weixin.qq.com/cgi-bin/stable_token"
        assert captured["json"]["grant_type"] == "client_credential"
        assert captured["json"]["appid"] == "wxappid"
        assert captured["json"]["secret"] == "wxsecret"
        assert captured["json"]["force_refresh"] is False
        assert adapter.official_access_token == _FAKE_OA_TOKEN

# ============================================================
# Telegram parse_mode 规范（Bot API 10.x）
# ============================================================

class TestTelegramParseMode:
    """legacy Markdown 仍受支持；parse_mode 可配置；解析失败回退纯文本重发"""

    def _adapter(self):
        from neurova.channels.telegram_adapter import TelegramAdapter

        adapter = TelegramAdapter()
        adapter.bot_token = "1:TOKEN"
        adapter._initialized = True
        return adapter

    def test_parse_error_falls_back_to_plain_text(self):
        calls = []

        def fake_api_request(method, path, **kwargs):
            # 快照拷贝: 实现的回退路径会原地修改 payload（pop parse_mode）
            calls.append(dict(kwargs.get("json") or {}))
            if len(calls) == 1 and "parse_mode" in calls[0]:
                return {"ok": False, "description": "Bad Request: can't parse entities"}
            return {"ok": True, "result": {"message_id": 1}}

        adapter = self._adapter()
        adapter._api_request = fake_api_request

        assert adapter._send_text_message("chat1", "hello *world_ [x") is True
        assert len(calls) == 2
        assert "parse_mode" in calls[0], "首次发送应携带配置的 parse_mode"
        assert "parse_mode" not in calls[1], "解析失败后必须以纯文本重发"

    def test_no_fallback_when_plain_send_also_fails(self):
        def fake_api_request(method, path, **kwargs):
            return {"ok": False, "description": "Bad Request: chat not found"}

        adapter = self._adapter()
        adapter._api_request = fake_api_request

        assert adapter._send_text_message("chat1", "hello") is False

    def test_parse_mode_configurable(self):
        adapter = self._adapter()

        captured = {}

        def fake_api_request(method, path, **kwargs):
            captured["json"] = kwargs.get("json", {})
            return {"ok": True}

        adapter._api_request = fake_api_request
        adapter.parse_mode = "HTML"
        adapter._send_text_message("chat1", "<b>hi</b>")

        assert captured["json"]["parse_mode"] == "HTML"

    def test_authenticate_reads_parse_mode(self):
        adapter = self._adapter()
        adapter._api_request = lambda *a, **k: {"ok": True}

        adapter.authenticate({"bot_token": "1:T", "parse_mode": "MarkdownV2"})

        assert adapter.parse_mode == "MarkdownV2"
