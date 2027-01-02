# -*- coding: utf-8 -*-
"""受治理的实时桌面 MCP 面（`/v1/mcp/desktop-realtime`，R4 MCP host）。

把实时桌面能力（Realtime Lane）以受治理 MCP tools 暴露给外部编码代理（MCP host）：

- `desktop_realtime_status`（只读、脱敏）：state/lane/capability/覆盖层摘要（计数、版本、
  注记长度与哈希，**无 note 原文**）/safety 计数与待评审单/hud/media_policy，无密钥；
- `desktop_realtime_start`：启动实时会话（转交 `realtime_host.startRealtimeForSession`
  单源：同一道能力门 `negotiateRealtimeCapability`、同一装配与泵送生命周期）；
- `desktop_realtime_stop`：停止并回收（转交 `stopRealtimeForSession`）；
- `desktop_realtime_text`：文字指令（转交 `submitRealtimeText`）；
- `desktop_realtime_review`：人工批准 `review_required` 评审单（转交
  `approveRealtimeReview`，approver=调用者身份）。

**治理口径**：
- 鉴权复用 `mcp_ontology_server._resolveIdentity`（X-Service-Token / X-API-Key / Bearer
  JWT 任一成立，全不成立 fail-closed 401），不造第二份鉴权；请求边界写一次身份通道
  （§3 条款「工具与 MCP 侧各自的边界」）；
- 会话作用域 = 凭据租户（`_tenantOf(user)`）+ session 参数；仅属主本人或同租户 admin
  可操作；不存在/非属主/跨租户一律同形 `session_access_denied`，不泄露存在性；
- **写面开关** `NEUROVA_MCP_DESKTOP_REALTIME` 默认关：未显式置 `1/true/yes/on` 时四个写
  工具结构化拒绝 `capability_disabled` 并点名开关；`desktop_realtime_status` 只读仍可用；
- 动作仍经 `RealtimeSession` → `RealtimeSafetyStack`（`review_required` 恒停人工批准，
  发送/凭据/永久删除不豁免）与既有能力门/安全栈，不绕过；
- 审计沿用 `desktop_audit`（工具名 `realtime_mcp`，只记动作/结果/计数摘要，不记原文与
  密钥）；
- 输出有界：复用 `mcp_agent_tools_server` 的三层截断纪律与密钥形态脱敏。

只读红线：**不往** `mcp_agent_tools_server`（只读五件套）加写工具；本面独立挂载，
挂载约定同 `/v1/mcp/agent-tools`（深路径先挂、无尾斜杠 307 归一、include_in_schema=False、
挂载失败 logger.error 出声）。
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import os
import time
from typing import Any, Dict, Optional, Tuple

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import ToolAnnotations
from starlette.responses import JSONResponse

from neurova.core.identity_context import set_request_user_id
from neurova.core.logger import get_logger
from neurova.mcp_agent_tools_server import (
    MAX_QUERY_CHARS,
    _boundedPayload,
    _clipText,
    _clipTexts,
)
from neurova.mcp_ontology_server import (
    _currentUserFromContext,
    _resolveIdentity,
    _tenantOf,
)

logger = get_logger(__name__)

MCP_REALTIME_DESKTOP_SERVER_NAME = "neurova-desktop-realtime"
MCP_REALTIME_DESKTOP_VERSION = "1.0.0"

#: 写面开关（默认关；显式开启才放行 start/stop/text/review）
WRITE_SWITCH_ENV = "NEUROVA_MCP_DESKTOP_REALTIME"

MAX_SESSION_ID_CHARS = 128
MAX_REVIEW_ID_CHARS = 256
MAX_MODEL_REF_CHARS = 128
MIN_FPS = 1.0
MIN_FRAME_EDGE = 64
MAX_FRAME_EDGE = 3840

_MCP_INSTRUCTIONS = (
    "Neurova 实时桌面（Realtime Lane）受治理 MCP 面：读取会话实时状态"
    "（desktop_realtime_status，只读脱敏）、启动/停止实时会话"
    "（desktop_realtime_start / desktop_realtime_stop）、送入文字指令"
    "（desktop_realtime_text）、批准停在 review_required 的人工评审"
    "（desktop_realtime_review）。写工具需显式开关 NEUROVA_MCP_DESKTOP_REALTIME=on；"
    "所有工具按调用凭据租户与会话属主校验（跨租户/非属主同形拒绝）；动作经实时安全栈"
    "与桌面审计，发送/凭据/永久删除不豁免人工批准。"
)

_SERVER = MCPServer(
    name=MCP_REALTIME_DESKTOP_SERVER_NAME,
    instructions=_MCP_INSTRUCTIONS,
    version=MCP_REALTIME_DESKTOP_VERSION,
)

_READ_ONLY = ToolAnnotations(readOnlyHint=True)
_WRITE_CONTROL = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
_WRITE_IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True
)

_SECRET_KEYS = frozenset({
    "api_key", "apikey", "secret", "password", "passwd", "token",
    "access_token", "refresh_token", "authorization",
})


# ── 治理：开关 / 脱敏 / 审计 / 会话访问 ─────────────────────────────────────

def desktopRealtimeMcpEnabled(env: Optional[Dict[str, str]] = None) -> bool:
    """写面开关：默认关，仅显式 `1/true/yes/on` 开启。"""
    source = os.environ if env is None else env
    raw = str(source.get(WRITE_SWITCH_ENV, "") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _elapsedMs(started: float) -> float:
    return (time.perf_counter() - started) * 1000.0


def _scrubSecrets(value: Any) -> Any:
    """递归去密钥键 + 凭据形态脱敏（复用 `redactSensitiveText` 单源）。"""
    from neurova.computer_use.realtime_safety import redactSensitiveText

    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in value.items():
            if str(key).strip().lower() in _SECRET_KEYS:
                continue
            out[key] = _scrubSecrets(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_scrubSecrets(item) for item in value]
    if isinstance(value, str):
        return redactSensitiveText(value)
    return value


def _finalize(payload: Dict[str, Any]) -> Dict[str, Any]:
    """输出三层有界纪律：去密钥/脱敏 → 单字段裁剪 → 整体 JSON 体兜底。"""
    return _boundedPayload(_clipTexts(_scrubSecrets(payload)))


def _reject(code: str, detail: str, *, reason: str = "", **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "ok": False,
        "rejected": True,
        "code": str(code or "rejected"),
        "reason": str(reason or code or "rejected"),
        "detail": str(detail or ""),
    }
    payload.update(extra)
    return _finalize(payload)


def _denied() -> Dict[str, Any]:
    return _reject("session_access_denied", "会话不存在或当前凭据无权访问",
                   reason="session_access_denied")


def _writeGate() -> Optional[Dict[str, Any]]:
    if desktopRealtimeMcpEnabled():
        return None
    return _reject(
        "capability_disabled",
        "MCP 实时桌面写面未开启（设 %s=on 显式开启）" % WRITE_SWITCH_ENV,
        reason="capability_disabled",
    )


def _normalizeSessionId(value: Any) -> Tuple[str, Optional[Dict[str, Any]]]:
    sid = str(value or "").strip()
    if not sid:
        return "", _reject("missing_params", "session_id 不能为空")
    if len(sid) > MAX_SESSION_ID_CHARS:
        return "", _reject(
            "missing_params",
            "session_id 过长（%d 字符，上限 %d）" % (len(sid), MAX_SESSION_ID_CHARS),
        )
    return sid, None


def _normalizeReviewId(value: Any) -> Tuple[str, Optional[Dict[str, Any]]]:
    rid = str(value or "").strip()
    if not rid:
        return "", _reject("missing_params", "review_id 不能为空", reason="empty_review_id")
    if len(rid) > MAX_REVIEW_ID_CHARS:
        return "", _reject(
            "missing_params",
            "review_id 过长（%d 字符，上限 %d）" % (len(rid), MAX_REVIEW_ID_CHARS),
        )
    return rid, None


def _textRejection(text: Any, label: str = "text") -> Optional[Dict[str, Any]]:
    raw = str(text or "")
    if len(raw) > MAX_QUERY_CHARS:
        return _reject(
            "missing_params",
            "%s 过长（%d 字符，上限 %d）" % (label, len(raw), MAX_QUERY_CHARS),
        )
    return None


def _normalizeRef(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if len(text) > MAX_MODEL_REF_CHARS:
        return None
    return text


def _normalizeFps(value: Any) -> Tuple[Optional[float], Optional[Dict[str, Any]]]:
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None, _reject("missing_params", "fps 非法")
    if not math.isfinite(rate):
        return None, _reject("missing_params", "fps 非法")
    from neurova.computer_use.stream_lane import STREAM_PRODUCER_MAX_FPS

    return max(MIN_FPS, min(rate, float(STREAM_PRODUCER_MAX_FPS))), None


def _normalizeMaxEdge(value: Any) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    try:
        edge = int(value)
    except (TypeError, ValueError):
        return None, _reject("missing_params", "max_edge 非法")
    return max(MIN_FRAME_EDGE, min(edge, MAX_FRAME_EDGE)), None


def _manager() -> Any:
    from neurova.computer_use import get_computer_use_manager

    return get_computer_use_manager()


def _findSession(session_id: str) -> Optional[Dict[str, Any]]:
    from neurova.session_repository import get_session_repository

    summaries = get_session_repository().list_sessions() or []
    target = str(session_id)
    for item in summaries:
        if isinstance(item, dict) and str(item.get("session_id") or "") == target:
            return item
    return None


def _authorizeSession(
    user: Dict[str, Any], session_id: str,
) -> Tuple[Optional[Any], Optional[Dict[str, Any]]]:
    """属主本人或同租户 admin；不存在/非属主/跨租户同形拒绝（不泄露存在性）。"""
    from neurova.auth.user_group_model import resolveDepartmentByUserId
    from neurova.computer_use.scoped_state import SessionScope

    record = _findSession(session_id)
    if record is None:
        return None, _denied()
    owner = str(record.get("user_id") or "")
    if not owner:
        return None, _denied()
    try:
        info = resolveDepartmentByUserId(owner) or {}
        ownerTenant = str(info.get("tenant_id") or "default")
    except Exception:  # noqa: BLE001 - 属主租户不可判按拒绝（fail-closed）
        return None, _denied()
    tenant = _tenantOf(user)
    if ownerTenant != tenant:
        return None, _denied()
    role = str(user.get("role") or "user")
    uid = str(user.get("user_id") or "")
    if role != "admin" and owner != uid:
        return None, _denied()
    try:
        return SessionScope(tenant, session_id), None
    except ValueError:
        return None, _denied()


def _auditToolCall(
    user: Optional[Dict[str, Any]], action: str, session_id: str,
    payload: Dict[str, Any], durationMs: float,
) -> None:
    """写面工具调用落既有 desktop_audit（只记摘要，不记原文/密钥；失败不阻断工具流）。"""
    try:
        from neurova.security.desktop_audit import get_desktop_audit_store

        data = payload if isinstance(payload, dict) else {}
        ok = bool(data.get("ok"))
        code = str(data.get("code") or data.get("reason") or "")
        evidence: Dict[str, Any] = {
            "action": str(action),
            "session_id": str(session_id or "")[:MAX_SESSION_ID_CHARS],
            "tenant_id": _tenantOf(user) if isinstance(user, dict) else "",
            "ok": ok,
            "code": code[:64],
            "reason": str(data.get("reason") or "")[:120],
            "detail": _clipText(data.get("detail") or "", 240),
        }
        for key in ("review_id", "approver", "text_chars", "stopped", "state"):
            if key in data:
                evidence[key] = data[key]
        evidence = _scrubSecrets(evidence)
        get_desktop_audit_store().record_computer_action(
            "realtime_mcp",
            {},
            {
                "success": ok,
                "action_result": {
                    "effect": "confirmed" if ok else "refused",
                    "route": "realtime",
                    "delivery": "not_applicable",
                    "refusal_code": None if ok else (code or "rejected"),
                    "evidence": evidence,
                },
            },
            float(durationMs),
            user_id=str((user or {}).get("user_id") or "") or None,
            session_id=str(session_id or "") or None,
        )
    except Exception:  # noqa: BLE001 - 审计失败不阻断工具执行
        logger.debug("MCP 实时桌面审计记录失败（不阻断）", exc_info=True)


# ── 脱敏读面 ────────────────────────────────────────────────────────────────

def _redactedOverlay(rawState: Any) -> Dict[str, Any]:
    """覆盖层摘要：计数/版本/形状/注记长度与哈希；note 原文不出状态读面。"""
    from neurova.computer_use.overlay import (
        buildOverlayStatePayload,
        overlayEventSummary,
    )

    normalized = buildOverlayStatePayload(rawState if isinstance(rawState, dict) else {})
    notes: list = []
    for note in normalized.get("notes") or []:
        text = str(note.get("text") or "")
        clean = {k: v for k, v in note.items() if k != "text"}
        clean["text_len"] = len(text)
        clean["text_sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        notes.append(clean)
    marks = normalized.get("marks") or []
    revision = int(normalized.get("revision") or 0)
    return {
        "revision": revision,
        "coordinate_space": str(normalized.get("coordinate_space") or "frame_px"),
        "marks": len(marks),
        "notes": len(notes),
        "mark_shapes": [str(m.get("shape") or "") for m in marks],
        "note_digests": notes,
        "summary": overlayEventSummary(normalized) if (marks or notes or revision) else "",
    }


def _emptySafety() -> Dict[str, Any]:
    return {
        "evaluated": 0, "blocked": 0, "review_required": 0,
        "second_layer_called": 0, "by_code": {}, "second_layer": {},
        "auto_review": {}, "misalignment": {}, "pending_reviews": [],
    }


def _redactedRuntimeStatus(status: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(status, dict):
        return None
    runtimeStatus = dict(status)
    sessionStatus = dict(runtimeStatus.get("session") or {})
    sessionStatus["overlay"] = _redactedOverlay(sessionStatus.get("overlay"))
    runtimeStatus["session"] = sessionStatus
    return runtimeStatus


def _capabilityProbe(runtime: Any = None) -> Dict[str, Any]:
    try:
        if runtime is not None:
            return dict(runtime.capability())
        from neurova.computer_use.realtime_session import negotiateRealtimeCapability

        return dict(negotiateRealtimeCapability())
    except Exception as exc:  # noqa: BLE001 - 能力探测失败如实点名，不拖垮状态读面
        return {
            "available": False, "mode": "fallback",
            "reason": "capability_probe_error", "error_type": type(exc).__name__,
        }


# ── 工具：desktop_realtime_status（只读）────────────────────────────────────

@_SERVER.tool(
    name="desktop_realtime_status",
    description="读取指定会话的实时桌面会话状态（只读、脱敏）：state/active/lane/capability/"
                "覆盖层摘要（计数/版本/注记长度与哈希，无 note 原文）/safety 计数与待评审单/"
                "hud/media_policy，不含密钥。按调用凭据租户与会话属主（或同租户 admin）校验，"
                "不存在/非属主/跨租户同形拒绝且不泄露存在性。",
    annotations=_READ_ONLY,
)
async def desktopRealtimeStatus(ctx: Context, session_id: str) -> dict:
    from neurova.computer_use import realtime_host as rh
    from neurova.computer_use.native_hud import nativeHudStatus
    from neurova.computer_use.realtime_session import REALTIME_CONTRACT, mediaPolicy

    user = _currentUserFromContext(ctx)
    sid, rejection = _normalizeSessionId(session_id)
    if rejection is not None:
        return rejection
    scope, denial = _authorizeSession(user, sid)
    if denial is not None:
        return denial
    runtime = rh.activeRealtimeForScope(scope)
    entry = rh.getRealtimeEntry(scope)
    try:
        hud = nativeHudStatus(scope)
    except Exception as exc:  # noqa: BLE001 - HUD 状态读取失败如实进状态面
        hud = {
            "enabled": False, "running": False,
            "reason": "status_error", "error": type(exc).__name__,
        }
    capability = _capabilityProbe(runtime)
    if runtime is not None:
        rt = runtime.status()
        sessionStatus = dict(rt.get("session") or {})
        safety = dict(sessionStatus.get("safety") or {})
        safety.setdefault("pending_reviews", [])
        payload: Dict[str, Any] = {
            "ok": True,
            "session_id": sid,
            "active": True,
            "state": str(sessionStatus.get("state") or "active"),
            "reason": str(sessionStatus.get("reason") or ""),
            "provider": str(sessionStatus.get("provider") or ""),
            "contract": sessionStatus.get("contract") or REALTIME_CONTRACT,
            "scope": {"tenant_id": scope.tenantId, "session_key": scope.sessionKey},
            "lane": dict(entry.lane) if entry is not None else {},
            "capability": capability,
            "runtime": rt.get("runtime"),
            "frames": rt.get("frames"),
            "audio": rt.get("audio"),
            "overlay": _redactedOverlay(sessionStatus.get("overlay")),
            "safety": safety,
            "slo": sessionStatus.get("slo") or {},
            "media_policy": rt.get("media_policy") or {},
            "provider_network": sessionStatus.get("provider_network") or {},
            "retention": sessionStatus.get("retention") or {},
            "hud": hud,
            "write_enabled": desktopRealtimeMcpEnabled(),
        }
    else:
        payload = {
            "ok": True,
            "session_id": sid,
            "active": False,
            "state": "inactive",
            "reason": "realtime_not_active",
            "provider": "",
            "contract": REALTIME_CONTRACT,
            "scope": {"tenant_id": scope.tenantId, "session_key": scope.sessionKey},
            "lane": None,
            "capability": capability,
            "runtime": None,
            "frames": None,
            "audio": None,
            "overlay": _redactedOverlay({}),
            "safety": _emptySafety(),
            "slo": {},
            "media_policy": mediaPolicy(),
            "provider_network": {},
            "retention": {},
            "hud": hud,
            "write_enabled": desktopRealtimeMcpEnabled(),
        }
    return _finalize(payload)


# ── 工具：desktop_realtime_start（写/控制）──────────────────────────────────

@_SERVER.tool(
    name="desktop_realtime_start",
    description="启动指定会话的实时桌面会话（受治理写面，需 NEUROVA_MCP_DESKTOP_REALTIME=on）："
                "属主或同租户 admin；能力门复用 realtime_host 同一道门（stream_disabled/"
                "no_realtime_capability 等如实拒绝）；provider 不可用如实点名；动作经 "
                "RealtimeSession → RealtimeSafetyStack（发送/凭据/永久删除停在 review_required "
                "等人工批准，不豁免）；审计走 desktop_audit。",
    annotations=_WRITE_CONTROL,
)
async def desktopRealtimeStart(
    ctx: Context,
    session_id: str,
    enable_audio: bool = True,
    enable_frames: bool = True,
    fps: float = 10.0,
    max_edge: int = 960,
    text: str = "",
    provider_id: str = "",
    model: str = "",
) -> dict:
    started = time.perf_counter()
    user = _currentUserFromContext(ctx)
    sid = str(session_id or "").strip()[:MAX_SESSION_ID_CHARS]
    try:
        gate = _writeGate()
        if gate is not None:
            _auditToolCall(user, "start", sid, gate, _elapsedMs(started))
            return gate
        sid, rejection = _normalizeSessionId(session_id)
        if rejection is not None:
            _auditToolCall(user, "start", sid, rejection, _elapsedMs(started))
            return rejection
        scope, denial = _authorizeSession(user, sid)
        if denial is not None:
            _auditToolCall(user, "start", sid, denial, _elapsedMs(started))
            return denial
        initialText = str(text or "").strip()
        textRejection = _textRejection(initialText)
        if textRejection is not None:
            _auditToolCall(user, "start", sid, textRejection, _elapsedMs(started))
            return textRejection
        fpsValue, fpsRejection = _normalizeFps(fps)
        if fpsRejection is not None:
            _auditToolCall(user, "start", sid, fpsRejection, _elapsedMs(started))
            return fpsRejection
        edgeValue, edgeRejection = _normalizeMaxEdge(max_edge)
        if edgeRejection is not None:
            _auditToolCall(user, "start", sid, edgeRejection, _elapsedMs(started))
            return edgeRejection
        providerId = _normalizeRef(provider_id)
        modelName = _normalizeRef(model)
        if providerId is None or modelName is None:
            payload = _reject(
                "missing_params",
                "provider_id/model 过长（上限 %d 字符）" % MAX_MODEL_REF_CHARS,
            )
            _auditToolCall(user, "start", sid, payload, _elapsedMs(started))
            return payload
        if not bool(enable_audio) and not bool(enable_frames) and not initialText:
            payload = _reject(
                "missing_params",
                "未请求任何媒体：至少开启 enable_audio 或 enable_frames 之一，或提供初始 text",
                reason="no_media_requested",
            )
            _auditToolCall(user, "start", sid, payload, _elapsedMs(started))
            return payload
        from neurova.api.endpoints.computer import (
            _realtimeForwarder,
            _realtimeUnavailableMessage,
        )
        from neurova.computer_use import realtime_host as rh

        loop = asyncio.get_running_loop()
        uid = str(user.get("user_id") or "")
        result = rh.startRealtimeForSession(
            scope,
            manager=_manager(),
            enableAudio=bool(enable_audio),
            enableFrames=bool(enable_frames),
            fps=fpsValue,
            maxEdge=edgeValue,
            providerId=providerId,
            model=modelName,
            eventForward=_realtimeForwarder(loop, sid),
            owner=uid,
        )
        if not result.get("ok"):
            code = str(result.get("code") or "realtime_start_failed")
            reason = str(result.get("reason") or code)
            if code == "realtime_unavailable":
                payload = _reject(
                    "unsupported_method", _realtimeUnavailableMessage(reason),
                    reason=reason, lane=result.get("lane") or {},
                )
            elif code == "realtime_provider_unavailable":
                payload = _reject(
                    "realtime_provider_unavailable",
                    "实时 provider 不可用：%s（配置 NEUROVA_REALTIME_* 或既有实时模型配置）" % reason,
                    reason=reason, provider=result.get("provider") or {},
                )
            elif code == "missing_params":
                payload = _reject("missing_params", "实时会话参数不足", reason=reason)
            else:
                payload = _reject(
                    code or "realtime_start_failed",
                    "实时会话启动失败：%s" % reason, reason=reason,
                )
            _auditToolCall(user, "start", sid, payload, _elapsedMs(started))
            return payload
        if initialText:
            sent = rh.submitRealtimeText(scope, initialText, source="mcp")
            if not sent.get("ok"):
                rh.stopRealtimeForSession(scope, reason="initial_text_failed")
                payload = _reject(
                    str(sent.get("code") or "initial_text_failed"),
                    "实时会话已建立但初始文字指令被拒，已回收会话",
                    reason=str(sent.get("reason") or "initial_text_failed"),
                )
                _auditToolCall(user, "start", sid, payload, _elapsedMs(started))
                return payload
        runtime = rh.activeRealtimeForScope(scope)
        status = _redactedRuntimeStatus(result.get("status")) or {}
        sessionStatus = dict(status.get("session") or {})
        payload = _finalize({
            "ok": True,
            "session_id": sid,
            "already_active": bool(result.get("already_active")),
            "state": str(sessionStatus.get("state") or "active"),
            "reason": str(sessionStatus.get("reason") or ""),
            "audio_enabled": bool(result.get("audio_enabled")),
            "frames_enabled": bool(result.get("frames_enabled")),
            "lane": result.get("lane") or {},
            "capability": _capabilityProbe(runtime),
            "status": status,
            "hud": result.get("hud"),
            "provider_network": result.get("provider_network") or {},
            "initial_text": (
                {"ok": True, "chars": len(initialText)} if initialText else None
            ),
            "write_enabled": True,
        })
        _auditToolCall(user, "start", sid, payload, _elapsedMs(started))
        return payload
    except Exception as exc:  # noqa: BLE001 - 审计后原样上抛，不吞异常
        _auditToolCall(
            user, "start", sid,
            {"ok": False, "code": "internal_error", "reason": type(exc).__name__},
            _elapsedMs(started),
        )
        raise


# ── 工具：desktop_realtime_stop（写/控制）───────────────────────────────────

@_SERVER.tool(
    name="desktop_realtime_stop",
    description="停止指定会话的实时桌面会话（受治理写面，需 NEUROVA_MCP_DESKTOP_REALTIME=on）："
                "回收采集/关闭 provider/取消泵送任务；未运行时如实 stopped=false/"
                "realtime_not_active；属主或同租户 admin。",
    annotations=_WRITE_IDEMPOTENT,
)
async def desktopRealtimeStop(ctx: Context, session_id: str) -> dict:
    started = time.perf_counter()
    user = _currentUserFromContext(ctx)
    sid = str(session_id or "").strip()[:MAX_SESSION_ID_CHARS]
    try:
        gate = _writeGate()
        if gate is not None:
            _auditToolCall(user, "stop", sid, gate, _elapsedMs(started))
            return gate
        sid, rejection = _normalizeSessionId(session_id)
        if rejection is not None:
            _auditToolCall(user, "stop", sid, rejection, _elapsedMs(started))
            return rejection
        scope, denial = _authorizeSession(user, sid)
        if denial is not None:
            _auditToolCall(user, "stop", sid, denial, _elapsedMs(started))
            return denial
        from neurova.computer_use import realtime_host as rh

        result = rh.stopRealtimeForSession(scope, reason="stopped")
        status = _redactedRuntimeStatus(result.get("status"))
        sessionStatus = dict((status or {}).get("session") or {})
        stopped = bool(result.get("stopped"))
        payload = _finalize({
            "ok": True,
            "session_id": sid,
            "stopped": stopped,
            "reason": str(result.get("reason") or ""),
            "state": str(
                sessionStatus.get("state") or ("stopped" if stopped else "inactive")
            ),
            "status": status,
            "hud": result.get("hud"),
            "write_enabled": True,
        })
        _auditToolCall(user, "stop", sid, payload, _elapsedMs(started))
        return payload
    except Exception as exc:  # noqa: BLE001 - 审计后原样上抛，不吞异常
        _auditToolCall(
            user, "stop", sid,
            {"ok": False, "code": "internal_error", "reason": type(exc).__name__},
            _elapsedMs(started),
        )
        raise


# ── 工具：desktop_realtime_text（写/控制）───────────────────────────────────

@_SERVER.tool(
    name="desktop_realtime_text",
    description="向指定会话的运行中实时桌面会话送入文字指令（受治理写面，需 "
                "NEUROVA_MCP_DESKTOP_REALTIME=on）：转交 submitRealtimeText 单源（与语音同入口）；"
                "无运行时 realtime_not_active、空文本 missing_params/empty_text、过长拒绝；"
                "属主或同租户 admin。",
    annotations=_WRITE_CONTROL,
)
async def desktopRealtimeText(ctx: Context, session_id: str, text: str = "") -> dict:
    started = time.perf_counter()
    user = _currentUserFromContext(ctx)
    sid = str(session_id or "").strip()[:MAX_SESSION_ID_CHARS]
    try:
        gate = _writeGate()
        if gate is not None:
            _auditToolCall(user, "text", sid, gate, _elapsedMs(started))
            return gate
        sid, rejection = _normalizeSessionId(session_id)
        if rejection is not None:
            _auditToolCall(user, "text", sid, rejection, _elapsedMs(started))
            return rejection
        scope, denial = _authorizeSession(user, sid)
        if denial is not None:
            _auditToolCall(user, "text", sid, denial, _elapsedMs(started))
            return denial
        rawText = str(text or "")
        textRejection = _textRejection(rawText)
        if textRejection is not None:
            _auditToolCall(user, "text", sid, textRejection, _elapsedMs(started))
            return textRejection
        from neurova.computer_use import realtime_host as rh

        result = rh.submitRealtimeText(scope, rawText, source="mcp")
        code = str(result.get("code") or "")
        reason = str(result.get("reason") or "")
        if code == "realtime_not_active":
            payload = _reject(
                "realtime_not_active", "该会话没有运行中的实时会话",
                reason=reason or code,
            )
        elif code == "missing_params":
            payload = _reject(
                "missing_params", "实时会话文字指令不能为空",
                reason=reason or "empty_text",
            )
        elif not result.get("ok"):
            payload = _reject(
                code or "realtime_rejected",
                "实时会话拒绝了文字指令：%s" % (reason or code),
                reason=reason or code,
            )
        else:
            payload = _finalize({
                "ok": True,
                "session_id": sid,
                "code": "",
                "reason": "",
                "outcome": dict(result.get("outcome") or {}),
                "text_chars": len(rawText),
                "write_enabled": True,
            })
        _auditToolCall(user, "text", sid, payload, _elapsedMs(started))
        return payload
    except Exception as exc:  # noqa: BLE001 - 审计后原样上抛，不吞异常
        _auditToolCall(
            user, "text", sid,
            {"ok": False, "code": "internal_error", "reason": type(exc).__name__},
            _elapsedMs(started),
        )
        raise


# ── 工具：desktop_realtime_review（写/控制）─────────────────────────────────

@_SERVER.tool(
    name="desktop_realtime_review",
    description="人工批准一笔停在 review_required 的实时动作评审单（受治理写面，需 "
                "NEUROVA_MCP_DESKTOP_REALTIME=on）：approver=调用者身份；转交 "
                "approveRealtimeReview 单源（单次放行）；过期/未知如实拒绝；属主或同租户 admin。",
    annotations=_WRITE_CONTROL,
)
async def desktopRealtimeReview(
    ctx: Context, session_id: str, review_id: str = "",
) -> dict:
    started = time.perf_counter()
    user = _currentUserFromContext(ctx)
    sid = str(session_id or "").strip()[:MAX_SESSION_ID_CHARS]
    try:
        gate = _writeGate()
        if gate is not None:
            _auditToolCall(user, "review", sid, gate, _elapsedMs(started))
            return gate
        sid, rejection = _normalizeSessionId(session_id)
        if rejection is not None:
            _auditToolCall(user, "review", sid, rejection, _elapsedMs(started))
            return rejection
        scope, denial = _authorizeSession(user, sid)
        if denial is not None:
            _auditToolCall(user, "review", sid, denial, _elapsedMs(started))
            return denial
        reviewId, reviewRejection = _normalizeReviewId(review_id)
        if reviewRejection is not None:
            _auditToolCall(user, "review", sid, reviewRejection, _elapsedMs(started))
            return reviewRejection
        from neurova.computer_use import realtime_host as rh

        uid = str(user.get("user_id") or "") or "mcp_user"
        result = rh.approveRealtimeReview(scope, reviewId, approver=uid)
        if result.get("code") == "realtime_not_active":
            payload = _reject(
                "realtime_not_active", "该会话没有运行中的实时会话",
                reason="realtime_not_active",
            )
        elif not result.get("approved"):
            rejectedCode = str(result.get("code") or "review_rejected")
            payload = _reject(
                rejectedCode, "评审单已过期或不存在，无法批准",
                reason=rejectedCode,
            )
        else:
            payload = _finalize({
                "ok": True,
                "session_id": sid,
                "approved": True,
                "review_id": str(result.get("review_id") or reviewId),
                "approver": str(result.get("approver") or uid),
                "tool": str(result.get("tool") or ""),
                "write_enabled": True,
            })
        _auditToolCall(user, "review", sid, payload, _elapsedMs(started))
        return payload
    except Exception as exc:  # noqa: BLE001 - 审计后原样上抛，不吞异常
        _auditToolCall(
            user, "review", sid,
            {"ok": False, "code": "internal_error", "reason": type(exc).__name__},
            _elapsedMs(started),
        )
        raise


# ── ASGI 挂载 ────────────────────────────────────────────────────────────────

def build_realtime_desktop_mcp_asgi():
    """构造实时桌面 MCP 面的裸 ASGI app（双鉴权 + 每请求独立运输）。

    运输与 `mcp_agent_tools_server.build_agent_tools_mcp_asgi` 同构：每请求新建
    StreamableHTTPSessionManager（stateless + json_response），不挂 app 级 lifespan
    （避免缓存单例 app 反复进出 portal 时的 anyio cancel scope 跨任务故障）。

    鉴权 fail-closed：X-Service-Token / X-API-Key / Bearer JWT 任一成立；全不成立 401。
    身份经 scope.state 传给 tool handler，并在请求边界写一次身份通道（§3）。
    """
    lowlevel = _SERVER._lowlevel_server

    async def asgi_entry(scope, receive, send):
        if scope["type"] != "http":
            return
        if scope.get("method") not in ("POST", "DELETE"):
            resp = JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32600, "message": "Method Not Allowed"}},
                status_code=405,
            )
            await resp(scope, receive, send)
            return
        user = await _resolveIdentity(scope)
        if user is None:
            resp = JSONResponse(
                {"detail": "MCP 端点需要服务令牌、API key 或 JWT"},
                status_code=401,
            )
            await resp(scope, receive, send)
            return
        set_request_user_id(user.get("user_id") or None)
        scope.setdefault("state", {})["neurova_user"] = user
        manager = StreamableHTTPSessionManager(
            app=lowlevel, stateless=True, json_response=True
        )
        async with manager.run():
            await manager.handle_request(scope, receive, send)

    return asgi_entry
