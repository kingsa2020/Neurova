# -*- coding: utf-8 -*-
"""实时会话生产装配与生命周期（Realtime Lane 的产品入口后端）。

R0/R1 切片的 `WindowsRealtimeRuntime` 此前只能由脚本/测试构造；本模块把它接成可被
HTTP 入口（`/v1/computer/desktop/realtime/*`）驱动的生产装配点：

- 装配顺序：真实时 provider 解析/创建（`NEUROVA_REALTIME_*` 显式配置优先，其次既有
  provider 配置）→ 能力门 `negotiateRealtimeCapability`（复用 `resolveStreamLane` 同一道门，
  facts 取自**将实际使用的实时模型**，不新造第二道门；连续帧/语音开关、系统权限照旧生效）→
  `WindowsRealtimeRuntime`（连续帧/音频采集 + RealtimeSession 同步安全栈）；
- 生命周期：泵送任务（provider 下行 → 会话单源处理）与会话同寿命；会话自行终止
  （provider 断线/失败）时泵送退出、运行时回收采集、宿主条目清除；显式停止先停运行时
  再取消任务；泵送被取消而会话仍在跑等价于停止，不留无人泵送的采集；
- 事件转发：会话事件里与 UI 相关的种类（status/safety_verdict/overlay/speech/
  voice_control）交调用方的转发回调（入口层广播为 computer_action 帧，前端零新订阅）；
  逐帧 `frame_meta` 与动作明细不在此转发（动作明细由工具层自身的 computer_action 帧下行）。
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Callable, Dict, Optional

from neurova.computer_use.overlay import buildOverlayStatePayload
from neurova.computer_use.realtime_providers import (
    createRealtimeProvider,
    resolveRealtimeProviderConfig,
)
from neurova.computer_use.realtime_safety import RealtimeSafetyStack
from neurova.computer_use.realtime_second_layer import (
    buildSecondLayerReviewer,
    secondLayerConfig,
)
from neurova.computer_use.realtime_session import (
    RealtimeProvider,
    negotiateRealtimeCapability,
)
from neurova.computer_use.realtime_windows import (
    WindowsRealtimeRuntime,
    getActiveRuntime,
)
from neurova.computer_use.scoped_state import SessionScope
from neurova.core.logger import get_logger
from neurova.llm.model_facts import ModelCapabilityFacts

logger = get_logger(__name__)

__all__ = [
    "FORWARDED_EVENT_KINDS",
    "RealtimeHostEntry",
    "startRealtimeForSession",
    "stopRealtimeForSession",
    "getRealtimeEntry",
    "activeRealtimeForScope",
    "submitRealtimeText",
    "approveRealtimeReview",
    "resetRealtimeHostForTest",
]

#: 需要送达 UI 通道的会话事件种类。
FORWARDED_EVENT_KINDS = ("status", "safety_verdict", "overlay", "speech", "voice_control")

_ACTIVE_STATES = ("active", "paused")

_LOCK = threading.RLock()
_ENTRIES: Dict[tuple, "RealtimeHostEntry"] = {}


class RealtimeHostEntry:
    """一次实时会话的宿主侧句柄：运行时 + 泵送任务（与会话同寿命）。"""

    __slots__ = (
        "scope", "runtime", "pumpTask", "loop", "owner", "lane",
        "startedAt", "endedAt", "endReason",
    )

    def __init__(
        self,
        scope: SessionScope,
        runtime: WindowsRealtimeRuntime,
        loop: asyncio.AbstractEventLoop,
        owner: str,
    ) -> None:
        self.scope = scope
        self.runtime = runtime
        self.loop = loop
        self.owner = str(owner or "")
        self.lane: Dict[str, Any] = {}
        self.pumpTask: Optional[asyncio.Task] = None
        self.startedAt = time.monotonic()
        self.endedAt: Optional[float] = None
        self.endReason = ""


def _key(scope: SessionScope) -> tuple:
    return (str(scope.tenantId or ""), str(scope.sessionKey or ""))


def _forwardingSink(
    scope: SessionScope, forward: Optional[Callable[[SessionScope, Dict[str, Any]], None]]
) -> Optional[Callable[[Dict[str, Any]], None]]:
    if not callable(forward):
        return None

    def sink(event: Dict[str, Any]) -> None:
        kind = str((event or {}).get("kind") or "")
        if kind not in FORWARDED_EVENT_KINDS:
            return
        forwarded = dict(event)
        if kind == "overlay":
            # R3 契约（单一事实源）：覆盖层状态只放 payload.overlay，五键形状由
            # buildOverlayStatePayload 产出（marks/notes/summary/revision/coordinate_space）；
            # 不再把 marks/notes/revision 等重复摊平到 payload 顶层。clear/clear_all 后
            # 空快照与递增 revision 原样下行，前端按 revision 单调消费并清空渲染。
            normalized = buildOverlayStatePayload(dict(event.get("payload") or {}))
            forwarded["payload"] = {"overlay": normalized}
            # 原生 HUD 消费同一份五键状态（与 WS 展示帧单源，不造第二套协议）
            try:
                from neurova.computer_use.native_hud import applyNativeHudOverlay

                applyNativeHudOverlay(scope, normalized)
            except Exception:
                logger.debug("原生 HUD 更新失败（不影响事件转发）", exc_info=True)
        try:
            forward(scope, forwarded)
        except Exception:
            logger.debug("实时会话事件转发失败", exc_info=True)

    return sink


def _providerMetaWithoutSecret(meta: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in dict(meta or {}).items() if k != "api_key"}


async def _pumpUntilEnd(entry: RealtimeHostEntry) -> None:
    try:
        await entry.runtime.pumpLoop()
    except asyncio.CancelledError:
        if entry.runtime.session.state() in _ACTIVE_STATES:
            entry.runtime.stop("pump_cancelled")
        raise
    finally:
        key = _key(entry.scope)
        with _LOCK:
            if _ENTRIES.get(key) is entry:
                _ENTRIES.pop(key, None)
        entry.endedAt = time.monotonic()
        entry.endReason = str(entry.runtime.session.status().get("reason") or "")
        try:
            from neurova.computer_use.native_hud import stopNativeHud

            stopNativeHud(entry.scope, reason=entry.endReason or "session_ended")
        except Exception:
            logger.debug("原生 HUD 随会话回收失败", exc_info=True)


def startRealtimeForSession(
    scope: SessionScope,
    *,
    actionDispatcher: Optional[Callable[..., Any]] = None,
    manager: Any = None,
    provider: Optional[RealtimeProvider] = None,
    providerId: str = "",
    model: str = "",
    enableAudio: bool = True,
    enableFrames: bool = True,
    fps: float = 10.0,
    maxEdge: int = 960,
    eventForward: Optional[Callable[[SessionScope, Dict[str, Any]], None]] = None,
    owner: str = "",
) -> Dict[str, Any]:
    """为一个会话装配并启动实时会话（须在运行中的事件循环内调用）。

    返回 `ok` 与点名原因；失败形态一律诚实（不伪启动、不留半启动的采集）：
    - `realtime_provider_unavailable`：provider 不可创建（未配置/WebRTC 传输未实现）；
    - `realtime_unavailable`：能力门不过（`stream_disabled`/`no_realtime_capability`/
      `permission_denied`/`system_permission_missing`）；
    - `connect_failed`：provider 连接被拒（会话 failed，采集未起）。
    音视频全关（纯文字会话）由宿主放行，入口层按自身请求契约决定是否拒绝。
    """
    if not isinstance(scope, SessionScope):
        raise TypeError("startRealtimeForSession 只接受 SessionScope(tenantId, sessionKey)")
    loop = asyncio.get_running_loop()
    key = _key(scope)
    with _LOCK:
        existing = _ENTRIES.get(key)
        if existing is not None and existing.runtime.session.state() not in _ACTIVE_STATES:
            _ENTRIES.pop(key, None)
            existing = None
    if existing is not None:
        try:
            from neurova.computer_use.native_hud import nativeHudStatus

            hudStatus = nativeHudStatus(scope)
        except Exception:
            hudStatus = None
        return {
            "ok": True, "already_active": True, "code": "", "reason": "",
            "audio_enabled": existing.runtime.audio is not None,
            "frames_enabled": existing.runtime.producer is not None,
            "lane": dict(existing.lane), "status": existing.runtime.status(),
            "hud": hudStatus,
            "provider_network": dict(
                getattr(existing.runtime.session.provider, "network", {}) or {}
            ),
        }
    providerObj = provider
    resolvedModel = str(model or "")
    resolvedProvider = str(providerId or "")
    if providerObj is None:
        cfg = resolveRealtimeProviderConfig(providerId=providerId, model=model)
        providerObj, providerMeta = createRealtimeProvider(cfg)
        if providerObj is None:
            return {
                "ok": False, "code": "realtime_provider_unavailable",
                "reason": str(providerMeta.get("reason") or "realtime_provider_unavailable"),
                "provider": _providerMetaWithoutSecret(providerMeta),
            }
        resolvedModel = str(cfg.get("model") or resolvedModel)
        resolvedProvider = str(cfg.get("provider") or resolvedProvider)
    else:
        resolvedModel = str(getattr(providerObj, "model", "") or resolvedModel)
    facts = ModelCapabilityFacts(
        provider_id=resolvedProvider,
        model=resolvedModel,
        realtime=True,
        evidence={"realtime": "explicit_realtime_provider"},
    )
    lane = negotiateRealtimeCapability(facts=facts, manager=manager)
    if not lane.get("available"):
        return {
            "ok": False, "code": "realtime_unavailable",
            "reason": str(lane.get("reason") or "unavailable"), "lane": dict(lane),
        }
    audioOn = bool(enableAudio) and bool(lane.get("voice_available"))
    safetyStack = RealtimeSafetyStack(
        secondLayerReviewer=buildSecondLayerReviewer(),
        secondLayerConfig=secondLayerConfig(),
    )
    runtime = WindowsRealtimeRuntime(
        scope,
        manager=manager,
        provider=providerObj,
        actionDispatcher=actionDispatcher,
        safetyStack=safetyStack,
        fps=fps,
        max_edge=maxEdge,
        enableFrames=bool(enableFrames),
        enableAudio=audioOn,
        eventSink=_forwardingSink(scope, eventForward),
        owner=owner,
    )
    status = runtime.start()
    if status.get("session", {}).get("state") != "active":
        return {
            "ok": False, "code": "connect_failed",
            "reason": str(status.get("session", {}).get("reason") or "connect_failed"),
            "status": status,
        }
    entry = RealtimeHostEntry(scope, runtime, loop, owner)
    entry.lane = dict(lane)
    entry.pumpTask = loop.create_task(_pumpUntilEnd(entry))
    with _LOCK:
        _ENTRIES[key] = entry
    try:
        from neurova.computer_use.native_hud import startNativeHud

        hudStatus = startNativeHud(scope, manager=manager)
    except Exception as exc:  # noqa: BLE001 - HUD 启动失败不拖垮实时会话
        logger.debug("原生 HUD 启动异常（不影响实时会话）: %s", type(exc).__name__)
        hudStatus = {
            "enabled": False, "running": False, "reason": "start_failed",
            "error": f"hud_start_failed: {type(exc).__name__}",
        }
    return {
        "ok": True, "already_active": False, "code": "", "reason": "",
        "audio_enabled": audioOn, "frames_enabled": bool(enableFrames),
        "lane": dict(lane), "status": status, "hud": hudStatus,
        "provider_network": dict(getattr(providerObj, "network", {}) or {}),
    }


def getRealtimeEntry(scope: SessionScope) -> Optional[RealtimeHostEntry]:
    with _LOCK:
        return _ENTRIES.get(_key(scope))


def activeRealtimeForScope(scope: SessionScope) -> Optional[WindowsRealtimeRuntime]:
    """该作用域下仍在跑（active/paused）的运行时；无则 None。"""
    entry = getRealtimeEntry(scope)
    runtime = entry.runtime if entry is not None else getActiveRuntime(
        scope.tenantId, scope.sessionKey
    )
    if runtime is None or runtime.session.state() not in _ACTIVE_STATES:
        return None
    return runtime


def stopRealtimeForSession(scope: SessionScope, *, reason: str = "stopped") -> Dict[str, Any]:
    """停止该会话的实时会话：先停运行时（回收采集、关闭 provider），再取消泵送任务。"""
    key = _key(scope)
    with _LOCK:
        entry = _ENTRIES.pop(key, None)
    try:
        from neurova.computer_use.native_hud import stopNativeHud

        hudStop = stopNativeHud(scope, reason=reason)
    except Exception as exc:  # noqa: BLE001 - HUD 回收失败不影响会话停止
        logger.debug("原生 HUD 停止异常: %s", type(exc).__name__)
        hudStop = {"stopped": False, "reason": "hud_stop_failed", "error": type(exc).__name__}
    runtime = entry.runtime if entry is not None else getActiveRuntime(
        scope.tenantId, scope.sessionKey
    )
    if runtime is None:
        return {"stopped": False, "reason": "realtime_not_active", "status": None, "hud": hudStop}
    status = runtime.stop(reason)
    task = entry.pumpTask if entry is not None else None
    if task is not None and not task.done():
        if entry.loop.is_closed():
            task.cancel()
        else:
            entry.loop.call_soon_threadsafe(task.cancel)
    return {"stopped": True, "reason": str(reason), "status": status, "hud": hudStop}


def submitRealtimeText(scope: SessionScope, text: Any, *, source: str = "rest") -> Dict[str, Any]:
    """文字指令进实时会话（与语音同入口；空文本与无会话如实拒绝）。"""
    runtime = activeRealtimeForScope(scope)
    if runtime is None:
        return {"ok": False, "code": "realtime_not_active", "reason": "realtime_not_active"}
    raw = str(text or "").strip()
    if not raw:
        return {"ok": False, "code": "missing_params", "reason": "empty_text"}
    outcome = runtime.session.submitText(raw, source=source)
    return {
        "ok": bool(outcome.get("accepted")),
        "code": "" if outcome.get("accepted") else str(outcome.get("reason") or "rejected"),
        "reason": str(outcome.get("reason") or ""),
        "outcome": outcome,
    }


def approveRealtimeReview(
    scope: SessionScope, reviewId: Any, *, approver: str = ""
) -> Dict[str, Any]:
    """人工批准一笔停在 review_required 的动作（过期/未知由安全栈如实拒绝）。"""
    runtime = activeRealtimeForScope(scope)
    if runtime is None:
        return {"approved": False, "code": "realtime_not_active"}
    return dict(runtime.session.approveReview(str(reviewId or ""), approver=approver or "rest_user"))


def resetRealtimeHostForTest() -> None:
    with _LOCK:
        entries = list(_ENTRIES.values())
        _ENTRIES.clear()
    for entry in entries:
        task = entry.pumpTask
        if task is not None and not task.done():
            if entry.loop.is_closed():
                task.cancel()
            else:
                entry.loop.call_soon_threadsafe(task.cancel)
        if entry.runtime.session.state() in _ACTIVE_STATES:
            entry.runtime.stop("reset_for_test")
    try:
        from neurova.computer_use.native_hud import resetNativeHudForTest

        resetNativeHudForTest()
    except Exception:
        logger.debug("测试重置原生 HUD 失败", exc_info=True)
