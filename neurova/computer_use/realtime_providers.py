# -*- coding: utf-8 -*-
"""真实时 provider 适配层（OpenAI Realtime-compatible WebSocket）。

在 R0 `RealtimeProvider` 契约之上提供可活验的真实协议实现：
- `OpenAIRealtimeWSProvider`：基于 `websockets` 同步客户端 + 后台读线程；
  上行 `session.update` / `session.input_video.frame` / `input_audio_buffer.append` /
  `conversation.item.create`（文本、function_call_output）/ `response.create` /
  `response.cancel`；下行解析文本增量、音频增量、转写、函数调用与覆盖层事件，
  经 `pump()` 交 `RealtimeSession` 既有派发/安全门/overlay 单源处理；
- 不落盘：音频/帧只在内存与协议帧中；统计不含密钥/完整 URL 查询串；
- `resolveRealtimeProviderConfig`：从既有 provider 配置解析实时模型（先认
  `model_facts.realtime` 单源，含嵌套 `metadata.type == "realtime"` / `api.live`），
  或读环境变量显式指定 WebSocket 端点；未实现 WebRTC 传输时如实返回
  `transport="webrtc"` 与 `supported_transport=False`，不伪连接。
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Mapping, Optional
from urllib.parse import quote, urlsplit

from neurova.computer_use.realtime_session import (
    AudioChunk,
    LocalDuplexProvider,
    RealtimeProvider,
    VideoFrame,
)

__all__ = [
    "WS_URL_ENV",
    "WS_MODEL_ENV",
    "WS_API_KEY_ENV",
    "WS_BASE_URL_ENV",
    "PROVIDER_ENV",
    "LOCAL_ONLY_ENV",
    "LOCAL_HOSTS_ENV",
    "localOnlyPolicy",
    "networkPolicySnapshot",
    "checkRealtimeEndpointAllowed",
    "defaultRealtimeTools",
    "buildRealtimeWsUrl",
    "OpenAIRealtimeWSProvider",
    "resolveRealtimeProviderConfig",
    "createRealtimeProvider",
]

WS_URL_ENV = "NEUROVA_REALTIME_WS_URL"
WS_MODEL_ENV = "NEUROVA_REALTIME_MODEL"
WS_API_KEY_ENV = "NEUROVA_REALTIME_API_KEY"
WS_BASE_URL_ENV = "NEUROVA_REALTIME_BASE_URL"
PROVIDER_ENV = "NEUROVA_REALTIME_PROVIDER"
LOCAL_ONLY_ENV = "NEUROVA_REALTIME_LOCAL_ONLY"
LOCAL_HOSTS_ENV = "NEUROVA_REALTIME_LOCAL_HOSTS"

_ON_VALUES = frozenset({"1", "true", "yes", "on"})
_OFF_VALUES = frozenset({"0", "false", "no", "off"})
_LOCAL_EGRESS = frozenset({"loopback", "private_network", "link_local", "local_name"})
_HOSTNAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
# 只认 RFC1918 / ULA 私网段；不用 ip.is_private（它把 TEST-NET、198.18/15、文档段也算私网）
_PRIVATE_IPV4_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_ULA_IPV6_NET = ipaddress.ip_network("fc00::/7")


def _parseAllowedHosts(raw: Any) -> tuple:
    hosts: List[str] = []
    invalid: List[str] = []
    for part in re.split(r"[,;\s]+", str(raw or "").strip()):
        entry = part.strip().lower()
        if not entry:
            continue
        if "/" in entry:
            try:
                hosts.append(str(ipaddress.ip_network(entry, strict=False)))
                continue
            except ValueError:
                invalid.append(entry[:60])
                continue
        try:
            hosts.append(str(ipaddress.ip_address(entry.strip("[]"))))
            continue
        except ValueError:
            pass
        if (
            len(entry) <= 253
            and ".." not in entry
            and _HOSTNAME_RE.match(entry)
        ):
            hosts.append(entry)
        else:
            invalid.append(entry[:60])
    return hosts, invalid


def localOnlyPolicy(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """本地/内网出站策略（默认关＝保持既有 provider 路由语义；非法值 fail-closed 开启）。"""
    envMap = os.environ if env is None else env
    invalid: List[str] = []
    raw = str(envMap.get(LOCAL_ONLY_ENV, "") or "").strip()
    lowered = raw.lower()
    if not raw:
        localOnly, source = False, "default"
    elif lowered in _ON_VALUES:
        localOnly, source = True, "env"
    elif lowered in _OFF_VALUES:
        localOnly, source = False, "env"
    else:
        localOnly, source = True, "env_invalid"
        invalid.append("local_only")
    allowedHosts, invalidHosts = _parseAllowedHosts(envMap.get(LOCAL_HOSTS_ENV, ""))
    return {
        "local_only": bool(localOnly),
        "source": source,
        "allowed_hosts": allowedHosts,
        "invalid_hosts": invalidHosts,
        "invalid": invalid,
    }


def networkPolicySnapshot(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """只读网络策略快照（无密钥/无 URL 查询串）。"""
    envMap = os.environ if env is None else env
    policy = localOnlyPolicy(envMap)
    policy["provider_env"] = str(envMap.get(PROVIDER_ENV, "") or "").strip()[:40]
    return policy


def _hostEgressClass(host: str) -> str:
    value = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not value:
        return "missing"
    if value == "localhost" or value.endswith(".localhost"):
        return "loopback"
    if value.endswith(".local"):
        return "local_name"
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return "external"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_loopback:
        return "loopback"
    if ip.is_link_local:
        return "link_local"
    if isinstance(ip, ipaddress.IPv6Address):
        return "private_network" if ip in _ULA_IPV6_NET else "external"
    if any(ip in net for net in _PRIVATE_IPV4_NETS):
        return "private_network"
    return "external"


def _allowlistMatch(host: str, entries: Any) -> bool:
    value = str(host or "").strip().strip("[]").lower().rstrip(".")
    if not value:
        return False
    try:
        hostIp = ipaddress.ip_address(value)
    except ValueError:
        hostIp = None
    for entry in entries or ():
        text = str(entry or "").strip().lower()
        if not text:
            continue
        if "/" in text:
            try:
                network = ipaddress.ip_network(text, strict=False)
            except ValueError:
                continue
            if hostIp is not None and hostIp.version == network.version and hostIp in network:
                return True
            continue
        try:
            entryIp = ipaddress.ip_address(text.strip("[]"))
        except ValueError:
            if hostIp is None and value == text.rstrip("."):
                return True
            continue
        if hostIp is not None and hostIp == entryIp:
            return True
    return False


def checkRealtimeEndpointAllowed(
    url: str, *, env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """检查实时 provider 目标端点是否允许出站（默认关只读分类；开启后仅本地/白名单）。"""
    policy = localOnlyPolicy(env)
    policyBlock = {
        "local_only": policy["local_only"],
        "source": policy["source"],
        "allowed_hosts": list(policy["allowed_hosts"]),
        "invalid_hosts": list(policy["invalid_hosts"]),
    }
    try:
        parsed = urlsplit(str(url or "").strip())
    except Exception:  # noqa: BLE001
        return {
            "allowed": False, "host": "", "egress": "", "local": False,
            "local_only": bool(policy["local_only"]),
            "reason": "invalid_url", "policy": policyBlock,
        }
    scheme = str(parsed.scheme or "").lower()
    if scheme not in ("ws", "wss", "http", "https"):
        return {
            "allowed": False, "host": "", "egress": "", "local": False,
            "local_only": bool(policy["local_only"]),
            "reason": "unsupported_scheme", "policy": policyBlock,
        }
    host = str(parsed.hostname or "").lower()
    if not host:
        return {
            "allowed": False, "host": "", "egress": "", "local": False,
            "local_only": bool(policy["local_only"]),
            "reason": "missing_host", "policy": policyBlock,
        }
    egressClass = _hostEgressClass(host)
    allowlisted = _allowlistMatch(host, policy["allowed_hosts"])
    local = egressClass in _LOCAL_EGRESS
    egress = "allowlisted" if allowlisted else egressClass
    result: Dict[str, Any] = {
        "allowed": True,
        "host": host,
        "egress": egress,
        "local": bool(local or allowlisted),
        "local_only": bool(policy["local_only"]),
        "reason": "",
        "policy": policyBlock,
    }
    if policy["local_only"] and not (local or allowlisted):
        result["allowed"] = False
        result["reason"] = "realtime_local_only_blocked"
    return result

_MAX_TEXT_BUFFER = 16_000
_MAX_AUDIO_BUFFER = 8 * 1024 * 1024
_MAX_EVENT_QUEUE = 64


def _getProviderManager():
    from neurova.llm.provider_manager import get_provider_manager

    return get_provider_manager()


def defaultRealtimeTools() -> List[Dict[str, Any]]:
    """默认暴露给实时模型的动作工具（函数名与既有 computer_* 工具同名直派）。"""
    return [
        {
            "type": "function",
            "name": "computer_type",
            "description": "向当前聚焦的可编辑控件键入文本（不发送/不提交）。",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string", "description": "要键入的文本"}},
                "required": ["text"],
            },
        },
        {
            "type": "function",
            "name": "computer_key",
            "description": "按下按键或组合键（如 enter / ctrl+c）。",
            "parameters": {
                "type": "object",
                "properties": {"key": {"type": "string"}},
                "required": ["key"],
            },
        },
        {
            "type": "function",
            "name": "computer_click",
            "description": "在屏幕坐标 (x, y) 点击。",
            "parameters": {
                "type": "object",
                "properties": {
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "button": {"type": "string"},
                },
                "required": ["x", "y"],
            },
        },
        {
            "type": "function",
            "name": "computer_point_at",
            "description": "在屏幕上定位并标注目标（只标注不点击）。",
            "parameters": {
                "type": "object",
                "properties": {"target_description": {"type": "string"}},
                "required": ["target_description"],
            },
        },
        {
            "type": "function",
            "name": "computer_overlay",
            "description": "在屏幕覆盖层添加标记/文本注记或清除（action=mark|note|clear|clear_all）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "shape": {"type": "string"},
                    "text": {"type": "string"},
                    "label": {"type": "string"},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "scope": {"type": "string"},
                },
                "required": ["action"],
            },
        },
    ]


def buildRealtimeWsUrl(baseUrl: str = "", model: str = "", *, url: str = "") -> str:
    """构造 OpenAI Realtime-compatible WebSocket URL（http→ws / https→wss）。"""
    if str(url or "").strip():
        return str(url).strip()
    base = str(baseUrl or "").strip().rstrip("/")
    if not base:
        raise ValueError("缺少实时端点 baseUrl/url")
    parsed = urlsplit(base)
    scheme = parsed.scheme.lower()
    if scheme in ("http", "ws"):
        wsScheme = "ws"
    elif scheme in ("https", "wss"):
        wsScheme = "wss"
    else:
        raise ValueError(f"不支持的实时端点协议: {scheme or '<empty>'}")
    path = parsed.path.rstrip("/")
    if not path.endswith("/realtime"):
        path = f"{path}/realtime"
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    query = f"model={quote(str(model or ''), safe='')}"
    netloc = parsed.netloc
    return f"{wsScheme}://{netloc}{path}?{query}"


def _safeUrlForStats(url: str) -> str:
    try:
        parsed = urlsplit(str(url or ""))
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    except Exception:  # noqa: BLE001
        return ""


def _slimToolOutput(result: Any, limit: int = 4000) -> str:
    try:
        def _strip(value: Any, depth: int = 0) -> Any:
            if depth > 3:
                return "…"
            if isinstance(value, (bytes, bytearray, memoryview)):
                return f"<{len(bytes(value))} bytes>"
            if isinstance(value, dict):
                out: Dict[str, Any] = {}
                for key, item in value.items():
                    lowered = str(key).lower()
                    if lowered in ("base64", "screenshot", "image", "payload"):
                        out[str(key)] = "<omitted>"
                    else:
                        out[str(key)] = _strip(item, depth + 1)
                return out
            if isinstance(value, (list, tuple)):
                return [_strip(item, depth + 1) for item in list(value)[:16]]
            if isinstance(value, str):
                return value if len(value) <= 800 else value[:800] + "…"
            return value

        return json.dumps(_strip(result), ensure_ascii=False, default=str)[:limit]
    except Exception:  # noqa: BLE001
        return json.dumps({"success": False, "error": "tool_output_unserializable"})


class OpenAIRealtimeWSProvider(RealtimeProvider):
    """OpenAI Realtime-compatible WebSocket provider（同步客户端 + 读线程）。"""

    name = "openai-realtime-ws"

    def __init__(
        self,
        *,
        name: Optional[str] = None,
        baseUrl: str = "",
        url: str = "",
        model: str = "",
        apiKey: str = "",
        headers: Optional[Mapping[str, str]] = None,
        instructions: str = "",
        tools: Optional[List[Dict[str, Any]]] = None,
        sessionConfig: Optional[Dict[str, Any]] = None,
        videoEventMode: str = "video_frame",
        audioFormat: str = "pcm16",
        outputModalities: Optional[List[str]] = None,
        createResponseOnText: bool = True,
        createResponseAfterToolResult: bool = True,
        connectTimeout: float = 10.0,
        maxSize: int = 8 * 1024 * 1024,
        network: Optional[Mapping[str, Any]] = None,
    ) -> None:
        if name:
            self.name = str(name)
        self.baseUrl = str(baseUrl or "")
        self.url = str(url or "")
        self.model = str(model or "")
        self.apiKey = str(apiKey or "")
        self.network = dict(network) if isinstance(network, Mapping) else {}
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.instructions = str(instructions or "")
        self.tools = list(tools) if tools is not None else defaultRealtimeTools()
        self.sessionConfig = dict(sessionConfig or {})
        self.videoEventMode = str(videoEventMode or "video_frame")
        self.audioFormat = str(audioFormat or "pcm16")
        self.outputModalities = list(outputModalities or ["text", "audio"])
        self.createResponseOnText = bool(createResponseOnText)
        self.createResponseAfterToolResult = bool(createResponseAfterToolResult)
        self.connectTimeout = float(connectTimeout or 10.0)
        self.maxSize = int(maxSize or 8 * 1024 * 1024)
        self.session = None
        self.connected = False
        self.wsUrl = ""
        self._ws: Any = None
        self._reader: Optional[threading.Thread] = None
        self._sendLock = threading.RLock()
        self._stateLock = threading.RLock()
        self._closing = False
        self.lastError: Dict[str, Any] = {}
        self._eventTypes: Dict[str, int] = {}
        self._stats = {
            "frames_sent": 0, "audio_sent": 0, "texts_sent": 0, "controls_sent": 0,
            "bytes_video": 0, "bytes_audio": 0, "events_received": 0,
            "tool_outputs_sent": 0, "connect_attempts": 0,
        }
        self._voiceQueue: Deque[str] = deque(maxlen=_MAX_EVENT_QUEUE)
        self._actionQueue: Deque[Dict[str, Any]] = deque(maxlen=_MAX_EVENT_QUEUE)
        self._speechQueue: Deque[Dict[str, Any]] = deque(maxlen=_MAX_EVENT_QUEUE)
        self._overlayQueue: Deque[Dict[str, Any]] = deque(maxlen=_MAX_EVENT_QUEUE)
        self._textBuffers: Dict[str, List[str]] = {}
        self._transcriptBuffers: Dict[str, List[str]] = {}
        self._audioBuffers: Dict[str, bytearray] = {}

    # ── 生命周期 ────────────────────────────────────────────────
    def bind(self, session: Any) -> None:
        self.session = session

    def _sessionPayload(self, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model,
            "instructions": self.instructions,
            "modalities": list(self.outputModalities),
            "input_audio_format": self.audioFormat,
            "output_audio_format": self.audioFormat,
            "tools": list(self.tools),
        }
        payload.update(self.sessionConfig)
        if isinstance(overrides, dict):
            payload.update(overrides)
        return payload

    def connect(self, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = dict(config or {})
        with self._stateLock:
            if self.connected:
                return {"connected": True, "provider": self.name, "transport": "websocket"}
            self._stats["connect_attempts"] += 1
            targetUrl = buildRealtimeWsUrl(
                str(cfg.get("baseUrl") or self.baseUrl),
                str(cfg.get("model") or self.model),
                url=str(cfg.get("url") or self.url),
            )
            if cfg.get("model"):
                self.model = str(cfg["model"])
            apiKey = str(cfg.get("apiKey") or self.apiKey or "")
            headers = dict(self.headers)
            headers.update({str(k): str(v) for k, v in (cfg.get("headers") or {}).items()})
            if apiKey:
                headers["Authorization"] = f"Bearer {apiKey}"
            self.wsUrl = targetUrl
            endpointCheck = checkRealtimeEndpointAllowed(targetUrl)
            if not endpointCheck.get("allowed"):
                reason = str(endpointCheck.get("reason") or "realtime_endpoint_blocked")
                self.lastError = {
                    "code": reason,
                    "message": f"{reason}: {endpointCheck.get('host') or ''}"[:200],
                }
                self.connected = False
                raise ConnectionError(reason)
        try:
            import websockets.sync.client as ws_sync

            ws = ws_sync.connect(
                targetUrl,
                additional_headers=headers,
                open_timeout=self.connectTimeout,
                close_timeout=2.0,
                max_size=self.maxSize,
                proxy=None,
            )
        except Exception as exc:  # noqa: BLE001 - 连接失败如实上抛（会话置 failed）
            with self._stateLock:
                self.lastError = {
                    "code": "connect_failed",
                    "message": f"{type(exc).__name__}: {str(exc)[:200]}",
                }
                self.connected = False
            raise ConnectionError(f"realtime_ws_connect_failed: {type(exc).__name__}") from exc
        with self._stateLock:
            self._ws = ws
            self.connected = True
            self._closing = False
            self.lastError = {}
        self._reader = threading.Thread(
            target=self._readerLoop, args=(ws,), name="neurova-realtime-ws-reader", daemon=True
        )
        self._reader.start()
        self._sendJson({"type": "session.update", "session": self._sessionPayload(cfg.get("session"))})
        return {"connected": True, "provider": self.name, "transport": "websocket"}

    def _readerLoop(self, ws: Any) -> None:
        try:
            while True:
                with self._stateLock:
                    if self._closing or not self.connected:
                        break
                try:
                    raw = ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
                except Exception as exc:  # noqa: BLE001 - 连接关闭/异常如实记错
                    with self._stateLock:
                        self.connected = False
                        if not self._closing:
                            self.lastError = {
                                "code": "connection_lost",
                                "message": f"{type(exc).__name__}",
                            }
                    break
                try:
                    event = json.loads(raw)
                except Exception:  # noqa: BLE001 - 非 JSON 帧忽略（计数）
                    continue
                if isinstance(event, dict):
                    self._handleServerEvent(event)
        finally:
            with self._stateLock:
                self.connected = False

    def close(self) -> None:
        with self._stateLock:
            self._closing = True
            ws = self._ws
            self.connected = False
            self._ws = None
        if ws is not None:
            try:
                ws.close()
            except Exception:  # noqa: BLE001 - 关闭失败不抛出
                pass
        reader = self._reader
        if reader is not None and reader.is_alive() and reader is not threading.current_thread():
            reader.join(timeout=1.0)
        self._reader = None

    def liveness(self) -> Dict[str, Any]:
        """连接存活度（读线程在断线/对端关闭时置 connected=False 并记原因码）。"""
        with self._stateLock:
            alive = bool(self.connected)
            reason = "" if alive else str((self.lastError or {}).get("code") or "disconnected")
        return {"alive": alive, "reason": reason}

    # ── 上行协议 ────────────────────────────────────────────────
    def _sendJson(self, event: Dict[str, Any]) -> bool:
        with self._sendLock:
            with self._stateLock:
                ws = self._ws
                connected = self.connected
            if ws is None or not connected:
                return False
            try:
                ws.send(json.dumps(event, ensure_ascii=False))
                return True
            except Exception as exc:  # noqa: BLE001
                with self._stateLock:
                    self.lastError = {
                        "code": "send_failed",
                        "message": f"{type(exc).__name__}",
                    }
                return False

    def sendVideo(self, frame: VideoFrame) -> bool:
        if not isinstance(frame, VideoFrame):
            return False
        payload = bytes(frame.payload or b"")
        b64 = base64.b64encode(payload).decode("ascii")
        mode = self.videoEventMode
        if mode == "none":
            return True
        if mode == "input_image":
            event = {
                "type": "conversation.item.create",
                "item": {
                    "type": "message",
                    "role": "user",
                    "content": [{
                        "type": "input_image",
                        "image_url": f"data:{frame.mime};base64,{b64}",
                    }],
                },
            }
        else:
            event = {
                "type": "session.input_video.frame",
                "format": str(frame.mime or "image/jpeg").split("/")[-1] or "jpeg",
                "data": b64,
            }
        sent = self._sendJson(event)
        if sent:
            with self._stateLock:
                self._stats["frames_sent"] += 1
                self._stats["bytes_video"] += len(payload)
        return sent

    def sendAudio(self, chunk: AudioChunk) -> bool:
        if not isinstance(chunk, AudioChunk):
            return False
        payload = bytes(chunk.payload or b"")
        event = {
            "type": "input_audio_buffer.append",
            "audio": base64.b64encode(payload).decode("ascii"),
        }
        sent = self._sendJson(event)
        if sent:
            with self._stateLock:
                self._stats["audio_sent"] += 1
                self._stats["bytes_audio"] += len(payload)
        return sent

    def sendText(self, text: str) -> bool:
        raw = str(text or "")
        event = {
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": raw}],
            },
        }
        ok = self._sendJson(event)
        if not ok:
            return False
        if self.createResponseOnText:
            self._sendJson({"type": "response.create"})
        with self._stateLock:
            self._stats["texts_sent"] += 1
        return True

    def sendControl(self, kind: str, payload: Optional[Dict[str, Any]] = None) -> None:
        k = str(kind or "")
        sent = False
        if k in ("pause", "interrupt", "stop"):
            sent = self._sendJson({"type": "response.cancel"})
        with self._stateLock:
            self._stats["controls_sent"] += 1
        return None if not sent else None

    def sendToolResult(self, callId: str, result: Any) -> bool:
        if not callId:
            return False
        event = {
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": str(callId),
                "output": _slimToolOutput(result),
            },
        }
        ok = self._sendJson(event)
        if ok:
            with self._stateLock:
                self._stats["tool_outputs_sent"] += 1
            if self.createResponseAfterToolResult:
                self._sendJson({"type": "response.create"})
        return ok

    # ── 下行事件解析 ────────────────────────────────────────────
    def _responseId(self, event: Dict[str, Any]) -> str:
        rid = event.get("response_id")
        if not rid:
            response = event.get("response")
            if isinstance(response, dict):
                rid = response.get("id")
        return str(rid or "default")

    def _queueAction(self, name: Any, arguments: Any, callId: Any = "") -> None:
        tool = str(name or "").strip()
        if not tool:
            return
        params: Any = {}
        if isinstance(arguments, dict):
            params = dict(arguments)
        else:
            try:
                parsed = json.loads(str(arguments or "{}"))
                params = parsed if isinstance(parsed, dict) else {"value": parsed}
            except Exception:  # noqa: BLE001 - 参数非法降级空参（安全门仍兜底）
                params = {}
        with self._stateLock:
            self._actionQueue.append({
                "tool": tool,
                "params": params,
                "callId": str(callId or ""),
            })

    def _handleServerEvent(self, event: Dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        rid = self._responseId(event)
        with self._stateLock:
            self._stats["events_received"] += 1
            self._eventTypes[etype] = int(self._eventTypes.get(etype, 0)) + 1

            def _append(buf: Dict[str, List[str]], key: str, delta: Any) -> None:
                if not delta:
                    return
                items = buf.setdefault(key, [])
                items.append(str(delta))
                if sum(len(x) for x in items) > _MAX_TEXT_BUFFER:
                    joined = "".join(items)[-_MAX_TEXT_BUFFER:]
                    buf[key] = [joined]

            if etype in ("response.output_text.delta", "response.text.delta"):
                _append(self._textBuffers, rid, event.get("delta"))
                return
            if etype in ("response.audio_transcript.delta", "response.output_audio_transcript.delta"):
                _append(self._transcriptBuffers, rid, event.get("delta"))
                return
            if etype in ("response.audio.delta", "response.output_audio.delta"):
                delta = event.get("delta")
                if isinstance(delta, str) and delta:
                    try:
                        decoded = base64.b64decode(delta)
                    except Exception:  # noqa: BLE001
                        decoded = b""
                    if decoded:
                        buf = self._audioBuffers.setdefault(rid, bytearray())
                        buf.extend(decoded)
                        if len(buf) > _MAX_AUDIO_BUFFER:
                            del buf[: len(buf) - _MAX_AUDIO_BUFFER]
                return
            if etype == "conversation.item.input_audio_transcription.completed":
                text = str(event.get("transcript") or "").strip()
                if text:
                    self._voiceQueue.append(text)
                return
            if etype == "response.function_call_arguments.done":
                self._queueAction(
                    event.get("name"), event.get("arguments"), event.get("call_id")
                )
                return
            if etype == "response.output_item.done":
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                itemType = str(item.get("type") or "")
                if itemType == "function_call":
                    self._queueAction(
                        item.get("name") or (item.get("function") or {}).get("name"),
                        item.get("arguments") or (item.get("function") or {}).get("arguments"),
                        item.get("call_id") or item.get("id"),
                    )
                elif itemType == "message":
                    for content in item.get("content") or []:
                        if isinstance(content, dict) and content.get("type") in ("output_text", "text"):
                            _append(self._textBuffers, rid, content.get("text"))
                return
            if etype in ("response.done", "response.completed"):
                text = "".join(self._textBuffers.pop(rid, []) or [])
                transcript = "".join(self._transcriptBuffers.pop(rid, []) or [])
                audioBuf = self._audioBuffers.pop(rid, bytearray())
                text = text or transcript
                if text or audioBuf:
                    self._speechQueue.append({
                        "text": text,
                        "audio": bytes(audioBuf) if audioBuf else None,
                    })
                return
            if etype in ("response.incomplete", "response.failed"):
                text = "".join(self._textBuffers.pop(rid, []) or [])
                transcript = "".join(self._transcriptBuffers.pop(rid, []) or [])
                audioBuf = self._audioBuffers.pop(rid, bytearray())
                if text or transcript or audioBuf:
                    self._speechQueue.append({
                        "text": text or transcript,
                        "audio": bytes(audioBuf) if audioBuf else None,
                    })
                if etype == "response.failed":
                    self.lastError = {
                        "code": str(event.get("code") or "response_failed"),
                        "message": str(event.get("message") or "response_failed")[:200],
                    }
                return
            if etype in ("computer.overlay", "session.overlay"):
                command = event.get("command") if isinstance(event.get("command"), dict) else {}
                if command:
                    self._overlayQueue.append(dict(command))
                return
            if etype == "error":
                nested = event.get("error") if isinstance(event.get("error"), dict) else {}
                self.lastError = {
                    "code": str(event.get("code") or nested.get("code") or "server_error"),
                    "message": str(
                        event.get("message") or nested.get("message") or "server_error"
                    )[:200],
                    "status": event.get("status") or nested.get("status"),
                }
                return
            if etype in ("session.created", "session.updated"):
                self.lastError = {}
                return

    def statsSnapshot(self) -> Dict[str, Any]:
        with self._stateLock:
            return {
                "provider": self.name,
                "transport": "websocket",
                "connected": bool(self.connected),
                "model": self.model,
                "url": _safeUrlForStats(self.wsUrl),
                **{key: int(value) for key, value in self._stats.items()},
                "event_types": dict(self._eventTypes),
                "last_error": dict(self.lastError or {}),
                "queued": {
                    "voice": len(self._voiceQueue),
                    "actions": len(self._actionQueue),
                    "speech": len(self._speechQueue),
                    "overlay": len(self._overlayQueue),
                },
            }

    # ── 泵送：把下行输出交 RealtimeSession 单源处理 ─────────────
    async def pump(self) -> Dict[str, Any]:
        session = self.session
        results: Dict[str, Any] = {
            "actions": [], "overlay": None, "speech": [], "voice": [],
        }
        if session is None:
            return results
        with self._stateLock:
            voiceTexts = list(self._voiceQueue)
            self._voiceQueue.clear()
            overlays = list(self._overlayQueue)
            self._overlayQueue.clear()
            actions = list(self._actionQueue)
            self._actionQueue.clear()
            speeches = list(self._speechQueue)
            self._speechQueue.clear()
        for text in voiceTexts:
            outcome = await session.handleVoiceTranscript(text, final=True)
            results["voice"].append(outcome)
        for command in overlays:
            results["overlay"] = session.applyOverlay(command)
        for item in actions:
            tool = str(item.get("tool") or "")
            params = dict(item.get("params") or {})
            callId = str(item.get("callId") or "")
            if tool in ("computer_overlay", "overlay"):
                snap = session.applyOverlay(params)
                results["overlay"] = snap
                results["actions"].append({
                    "tool": tool, "dispatched": True, "result": snap,
                })
                if callId:
                    self.sendToolResult(callId, snap)
                continue
            outcome = await session.dispatchAction(tool, params)
            results["actions"].append({
                "tool": tool,
                "dispatched": bool(outcome.get("dispatched")),
                "result": outcome,
            })
            if callId:
                self.sendToolResult(callId, outcome)
        for item in speeches:
            results["speech"].append(
                await session.emitSpeechAsync(item.get("text"), audio=item.get("audio"))
            )
        return results


def _modelEntries(provider: Any):
    meta = getattr(provider, "model_metadata", None)
    if isinstance(meta, dict):
        for modelId, item in meta.items():
            yield str(modelId), item if isinstance(item, dict) else {}
        return
    models = getattr(provider, "models", None)
    if isinstance(models, (list, tuple)):
        for item in models:
            modelId = getattr(item, "id", None) or (item.get("id") if isinstance(item, dict) else item)
            if modelId:
                yield str(modelId), item if isinstance(item, dict) else {}


def resolveRealtimeProviderConfig(
    *,
    providerId: str = "",
    model: str = "",
    env: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """解析真实时 provider 接入配置（env 显式覆盖优先，其次既有 provider 配置）。

    `NEUROVA_REALTIME_PROVIDER=local-duplex` 选择进程内本地假/本地双工 provider
    （零网络出站）；WS 端点路径附带 `network` 出站策略读数（`NEUROVA_REALTIME_LOCAL_ONLY`
    默认关，开启后仅允许 localhost/内网/链路本地/ULA/`.local`/显式白名单）。
    """
    envMap = os.environ if env is None else env
    providerChoice = str(envMap.get(PROVIDER_ENV, "") or "").strip().lower()
    if providerChoice:
        if providerChoice in ("local-duplex", "local_duplex"):
            modelId = str(envMap.get(WS_MODEL_ENV, "") or model or "local-duplex")
            return {
                "found": True,
                "source": "env",
                "provider": "local-duplex",
                "model": modelId,
                "protocol": "local-duplex",
                "transport": "in-process",
                "ws_url": "",
                "base_url": "",
                "api_key": "",
                "has_api_key": False,
                "supported_transport": True,
                "network": {
                    "allowed": True,
                    "local_only": True,
                    "source": "in_process",
                    "egress": "in_process",
                    "host": "",
                    "allowed_hosts": [],
                    "reason": "",
                },
            }
        return {
            "found": False,
            "reason": f"unsupported_realtime_provider: {providerChoice[:40]}",
        }
    wsUrl = str(envMap.get(WS_URL_ENV, "") or "").strip()
    if wsUrl:
        modelId = str(envMap.get(WS_MODEL_ENV, "") or model or "realtime")
        apiKey = str(envMap.get(WS_API_KEY_ENV, "") or "")
        return {
            "found": True,
            "source": "env",
            "provider": "env",
            "model": modelId,
            "protocol": "openai-realtime",
            "transport": "websocket",
            "ws_url": wsUrl,
            "base_url": str(envMap.get(WS_BASE_URL_ENV, "") or ""),
            "api_key": apiKey,
            "has_api_key": bool(apiKey),
            "supported_transport": True,
            "network": checkRealtimeEndpointAllowed(wsUrl, env=envMap),
        }
    explicitBase = str(envMap.get(WS_BASE_URL_ENV, "") or "").strip()
    if explicitBase:
        modelId = str(envMap.get(WS_MODEL_ENV, "") or model or "realtime")
        apiKey = str(envMap.get(WS_API_KEY_ENV, "") or "")
        builtUrl = buildRealtimeWsUrl(explicitBase, modelId)
        return {
            "found": True,
            "source": "env",
            "provider": "env",
            "model": modelId,
            "protocol": "openai-realtime",
            "transport": "websocket",
            "base_url": explicitBase,
            "ws_url": builtUrl,
            "api_key": apiKey,
            "has_api_key": bool(apiKey),
            "supported_transport": True,
            "network": checkRealtimeEndpointAllowed(builtUrl, env=envMap),
        }
    try:
        manager = _getProviderManager()
        providers = manager.list_providers()
    except Exception as exc:  # noqa: BLE001 - provider 配置读取失败如实返回
        return {"found": False, "reason": f"provider_manager_error: {type(exc).__name__}"}
    from neurova.llm import model_facts as _mf

    for provider in providers or []:
        pid = str(getattr(provider, "id", "") or "")
        if providerId and pid != providerId:
            continue
        for modelId, item in _modelEntries(provider):
            if model and modelId != model:
                continue
            try:
                facts = _mf.modelCapabilityFacts(
                    _mf.ModelRef(pid, modelId), provider=provider
                )
            except Exception:  # noqa: BLE001 - 单模型事实异常跳过
                continue
            if not facts.realtime:
                continue
            nested = item.get("metadata") if isinstance(item.get("metadata"), dict) else item
            apiBlock = nested.get("api") if isinstance(nested.get("api"), dict) else {}
            liveApi = apiBlock.get("live") if isinstance(apiBlock.get("live"), dict) else None
            realtimeApi = (
                apiBlock.get("realtime") if isinstance(apiBlock.get("realtime"), dict) else None
            )
            apiKey = str(getattr(provider, "api_key", "") or "")
            if liveApi or realtimeApi:
                base = (liveApi or realtimeApi or {}).get("base_url") or str(
                    getattr(provider, "base_url", "") or ""
                )
            else:
                base = str(getattr(provider, "base_url", "") or "")
            if liveApi is not None or str(nested.get("recommended_api") or "").lower() == "live":
                protocol = "openai-live"
                transport = "webrtc"
                supported = False
            else:
                protocol = "openai-realtime"
                transport = "websocket"
                supported = True
            wsUrlBuilt = buildRealtimeWsUrl(base, modelId) if transport == "websocket" else ""
            liveBase = str((liveApi or {}).get("base_url") or "") if liveApi else ""
            targetUrl = wsUrlBuilt or liveBase or base
            return {
                "found": True,
                "source": "provider_config",
                "provider": pid,
                "model": modelId,
                "protocol": protocol,
                "transport": transport,
                "base_url": base,
                "ws_url": wsUrlBuilt,
                "live_base_url": liveBase,
                "api_key": apiKey,
                "has_api_key": bool(apiKey),
                "supported_transport": supported,
                "network": checkRealtimeEndpointAllowed(targetUrl, env=envMap),
            }
    return {"found": False, "reason": "no_realtime_provider_configured"}


def createRealtimeProvider(config: Optional[Mapping[str, Any]] = None) -> tuple:
    """按解析配置创建真实时 provider；不支持/缺配置时如实返回 (None, reason)。

    返回值与 `meta` 均不含 API 密钥（密钥只进 provider 实例，不泄入状态面/日志）。
    """
    cfg = dict(config) if isinstance(config, Mapping) else resolveRealtimeProviderConfig()
    if not cfg.get("found"):
        return None, {
            "ok": False,
            "reason": str(cfg.get("reason") or "realtime_provider_not_found"),
        }
    transport = str(cfg.get("transport") or "").strip().lower()
    if transport == "in-process":
        provider = LocalDuplexProvider(
            name=str(cfg.get("provider") or "local-duplex"),
        )
        network = {
            "allowed": True,
            "local_only": True,
            "source": "in_process",
            "egress": "in_process",
            "host": "",
            "allowed_hosts": [],
            "reason": "",
        }
        provider.network = dict(network)
        return provider, {
            "ok": True,
            "provider": "local-duplex",
            "transport": "in-process",
            "protocol": str(cfg.get("protocol") or "local-duplex"),
            "model": str(cfg.get("model") or ""),
            "source": str(cfg.get("source") or ""),
            "has_api_key": False,
            "network": dict(network),
        }
    if transport == "websocket":
        network = cfg.get("network") if isinstance(cfg.get("network"), dict) else None
        if network is None:
            targetUrl = str(cfg.get("ws_url") or cfg.get("base_url") or "")
            network = checkRealtimeEndpointAllowed(targetUrl)
        if not network.get("allowed"):
            return None, {
                "ok": False,
                "reason": str(network.get("reason") or "realtime_endpoint_blocked"),
                "transport": "websocket",
                "host": str(network.get("host") or ""),
                "network": dict(network),
                "has_api_key": bool(cfg.get("api_key")),
            }
        provider = OpenAIRealtimeWSProvider(
            baseUrl=str(cfg.get("base_url") or ""),
            url=str(cfg.get("ws_url") or ""),
            model=str(cfg.get("model") or ""),
            apiKey=str(cfg.get("api_key") or ""),
            network=network,
        )
        return provider, {
            "ok": True,
            "provider": "openai-realtime-ws",
            "transport": "websocket",
            "model": str(cfg.get("model") or ""),
            "source": str(cfg.get("source") or ""),
            "has_api_key": bool(cfg.get("api_key")),
            "network": dict(network),
        }
    if transport == "webrtc":
        return None, {
            "ok": False,
            "reason": "webrtc_transport_not_implemented",
            "transport": "webrtc",
            "protocol": str(cfg.get("protocol") or "openai-live"),
            "provider": str(cfg.get("provider") or ""),
            "model": str(cfg.get("model") or ""),
            "has_api_key": bool(cfg.get("api_key")),
            "network": dict(cfg.get("network") or {}),
        }
    return None, {
        "ok": False,
        "reason": "unsupported_transport",
        "transport": transport,
    }
