# -*- coding: utf-8 -*-
"""电脑操控快慢双模解析器（A1，默认 auto，无人工阶段开关）。

## 事实来源（R6 单一事实源）

- 模型能力：只读 `llm/model_facts.py` 的 `ModelCapabilityFacts`（元数据 → 学习缓存
  → 既有预设/名称推断）；**本模块不解析模型、不复制能力推断表、不新增能力词表**。
- 环境能力：`computer_use.capability_state.reading()` 的四态读数（screenshot/input/
  uia/aria/vision）；未知按保守侧。
- 上下文分档：按 `context_window` 自动缩放 `max_followups`（未知/极短=0 只单锚点，
  短=2，常规=7，绝对上限 7）与是否允许坐标锚点；每次请求重算，无人工档位开关。
- 自动断路：按 `(tenant, model)` 滚动样本统计 fast 的失败率与未核实率；超阈值自动
  降 slow，冷却期后自动重试 fast（half-open），一次成功自动恢复；无需人工切换。
  `NEUROVA_CU_MODE=off/force_slow` 仅作运维 kill switch，`shadow` 仅作诊断。

## 判定顺序（与计划 §3.2 一致）

requested(off/force_slow) → slow(config_off)；事实缺失 → slow(model_unresolved)；
tool_use 非真 → slow(model_without_tool_use)；断路器打开 → slow(auto_circuit_open)；
fast 动作集合（vision+screenshot+input 可用 → 含坐标动作；否则语义子集）为空 →
slow(environment_capability_missing)；否则 fast(fast_vision_ready / fast_semantic_ready)。
`force_fast` 仅在 tool_use 为真时放行（测试/运维）；`shadow` 记录候选模式但执行 slow。
"""
from __future__ import annotations

import contextlib
import contextvars
import os
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Mapping, Optional, Tuple

__all__ = [
    "MODE_ENV",
    "MODE_FAST",
    "MODE_SLOW",
    "VALID_REQUESTED",
    "MAX_FOLLOWUPS_CAP",
    "MAX_TOTAL_ACTIONS",
    "MAX_BATCH_TEXT_CHARS",
    "SHORT_CONTEXT_TOKENS",
    "COORDS_MIN_CONTEXT_TOKENS",
    "MAX_PERCEPTION_IMAGES_HARD_CAP",
    "CIRCUIT_WINDOW",
    "CIRCUIT_MIN_SAMPLES",
    "CIRCUIT_FAILURE_RATE_THRESHOLD",
    "CIRCUIT_UNVERIFIED_RATE_THRESHOLD",
    "CIRCUIT_COOLDOWN_SECONDS",
    "FAST_ACTION_ORDER",
    "VISION_ONLY_ACTIONS",
    "SEMANTIC_ACTIONS",
    "ComputerUseModeDecision",
    "requestedMode",
    "fastLimitsForContext",
    "fastActionSet",
    "perceptionImageBudgetForContext",
    "recordFastOutcome",
    "circuitState",
    "autoCircuitOpen",
    "circuitSnapshot",
    "resolveComputerUseMode",
    "statusBlock",
    "resetCircuitForTest",
    "LOCAL_COMMAND_REASON",
    "inLocalCommandScope",
    "localCommandScope",
]

MODE_ENV = "NEUROVA_CU_MODE"
MODE_FAST = "fast"
MODE_SLOW = "slow"
MODE_AUTO = "auto"
VALID_REQUESTED = frozenset({"auto", "off", "force_slow", "force_fast", "shadow"})
LOCAL_COMMAND_REASON = "local_command"
#: 本地零模型命令（B1）执行作用域：用户显式命令不经模型选型，仍走同一
#: FastPlan 校验/授权/执行链；`NEUROVA_CU_MODE=off` kill switch 仍优先阻断。
_LOCAL_COMMAND_SCOPE: contextvars.ContextVar = contextvars.ContextVar(
    "neurova_cu_local_command", default=False
)
_LOCAL_COMMAND_ACTIONS: Tuple[str, ...] = ("scroll", "type", "paste", "key", "wait")


def inLocalCommandScope() -> bool:
    return bool(_LOCAL_COMMAND_SCOPE.get())


@contextlib.contextmanager
def localCommandScope():
    token = _LOCAL_COMMAND_SCOPE.set(True)
    try:
        yield
    finally:
        _LOCAL_COMMAND_SCOPE.reset(token)

#: 上下文窗口分档（token）：< COORDS_MIN 或未知=仅单锚点；< SHORT=短（2）；其余常规（7）
COORDS_MIN_CONTEXT_TOKENS = 8_192
SHORT_CONTEXT_TOKENS = 64_000
MAX_FOLLOWUPS_CAP = 7
MAX_TOTAL_ACTIONS = MAX_FOLLOWUPS_CAP + 1
MAX_BATCH_TEXT_CHARS = 5_000

#: 感知图预算硬上限（D5 单源；`TurnVisionBudget` 与模式解析共读）
MAX_PERCEPTION_IMAGES_HARD_CAP = 3

#: 自动断路器单源阈值（B4 读数按此调参；运维 kill switch 走环境变量）
CIRCUIT_WINDOW = 20
CIRCUIT_MIN_SAMPLES = 5
CIRCUIT_FAILURE_RATE_THRESHOLD = 0.6
CIRCUIT_UNVERIFIED_RATE_THRESHOLD = 0.8
CIRCUIT_COOLDOWN_SECONDS = 300.0

#: 快模动作名（结构安全 12 类）。动作名→既有工具名的唯一映射在
#: `fast_batch.FAST_ACTIONS`（A3），本处只定义「哪些动作属于哪类画像」。
FAST_ACTION_ORDER: Tuple[str, ...] = (
    "click", "click_element", "click_mark", "click_text", "scroll", "drag",
    "type", "paste", "key", "set_value", "wait", "open",
)
VISION_ONLY_ACTIONS = frozenset({"click", "click_mark", "click_text", "scroll", "drag"})
SEMANTIC_ACTIONS: Tuple[str, ...] = tuple(a for a in FAST_ACTION_ORDER if a not in VISION_ONLY_ACTIONS)

_CLOCK = __import__("time").monotonic


@dataclass(frozen=True)
class ComputerUseModeDecision:
    """一次模式判定的完整结果（可进结果信封/状态面/审计，无密钥）。"""

    mode: str = MODE_SLOW
    eligible: bool = False
    reason: str = ""
    requested: str = MODE_AUTO
    profile: Dict[str, Any] = field(default_factory=dict)
    fast_actions: Tuple[str, ...] = ()
    max_followups: int = 0
    allow_coords: bool = False
    circuit_open: bool = False
    candidate_mode: str = ""

    def asDict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "eligible": self.eligible,
            "reason": self.reason,
            "requested": self.requested,
            "profile": dict(self.profile),
            "fast_actions": list(self.fast_actions),
            "max_followups": self.max_followups,
            "allow_coords": self.allow_coords,
            "circuit_open": self.circuit_open,
            "candidate_mode": self.candidate_mode,
        }


# ── 请求模式（env 优先于 advanced 设置）──────────────────────────────


def requestedMode(
    settings: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """请求模式：`NEUROVA_CU_MODE` 显式优先 > `advanced.computer_use_mode` > auto。"""
    envMap = os.environ if env is None else env
    raw = str(envMap.get(MODE_ENV, "") or "").strip().lower()
    if raw in VALID_REQUESTED:
        return raw
    advanced: Mapping[str, Any] = settings or {}
    if settings is None:
        try:
            from neurova.core.app_settings import get_advanced_settings

            advanced = get_advanced_settings() or {}
        except Exception:  # noqa: BLE001 - 设置不可读按默认 auto（自动优先）
            advanced = {}
    configured = str(advanced.get("computer_use_mode") or MODE_AUTO).strip().lower()
    return configured if configured in VALID_REQUESTED else MODE_AUTO


# ── 上下文自适应分档（单源）──────────────────────────────────────────


def fastLimitsForContext(contextWindow: Optional[int]) -> Tuple[int, bool]:
    """上下文窗口 → (max_followups, allow_coords)。

    未知/极短 → 0（只允许单锚点、不发坐标）；短 → 2；常规 → 7（绝对上限）。
    """
    if contextWindow is None:
        return 0, False
    try:
        window = int(contextWindow)
    except (TypeError, ValueError):
        return 0, False
    if window <= 0 or window < COORDS_MIN_CONTEXT_TOKENS:
        return 0, False
    if window < SHORT_CONTEXT_TOKENS:
        return 2, True
    return MAX_FOLLOWUPS_CAP, True


def perceptionImageBudgetForContext(contextWindow: Optional[int]) -> int:
    """本轮感知图预算：与 `image_trim_policy` 长上下文分档同源，默认 1、硬上限 3。"""
    if contextWindow is None:
        return 1
    try:
        window = int(contextWindow)
    except (TypeError, ValueError):
        return 1
    try:
        from neurova.context.image_trim_policy import (
            LONG_CONTEXT_IMAGE_KEEP_WINDOW,
            LONG_CONTEXT_WINDOW_TOKENS,
            ULTRA_LONG_CONTEXT_IMAGE_KEEP_WINDOW,
            ULTRA_LONG_CONTEXT_WINDOW_TOKENS,
        )

        if window >= ULTRA_LONG_CONTEXT_WINDOW_TOKENS:
            return min(MAX_PERCEPTION_IMAGES_HARD_CAP, max(1, int(ULTRA_LONG_CONTEXT_IMAGE_KEEP_WINDOW) // 4))
        if window >= LONG_CONTEXT_WINDOW_TOKENS:
            # 长上下文放宽至少一张（仍受硬上限封顶）
            return min(MAX_PERCEPTION_IMAGES_HARD_CAP, max(1, int(LONG_CONTEXT_IMAGE_KEEP_WINDOW) // 4))
    except Exception:  # noqa: BLE001 - 策略不可读按默认 1
        pass
    return 1


def _envAvailable(env: Mapping[str, Any], axis: str) -> bool:
    value = env.get(axis)
    if isinstance(value, str):
        return value == "available"
    state = getattr(value, "state", None)
    if state is not None:
        return state == "available"
    return bool(value)


def fastActionSet(
    facts: Any,
    env: Optional[Mapping[str, Any]] = None,
    *,
    allowCoords: Optional[bool] = None,
) -> Tuple[str, ...]:
    """能力 → 快模动作面投影（A2 可见性与 A3 校验共用同一函数）。

    输入可用是前提；有 vision + 截图可用 → 全 12 类（含坐标）；否则当
    uia/aria 至少一个可用 → 语义子集（不含坐标/截图类）。两者都不满足 → 空。
    `allowCoords=False`（上下文窗口极小/未知）时坐标类同样剔除。
    """
    if facts is None:
        return ()
    env = dict(env or {})
    if not _envAvailable(env, "input"):
        return ()
    visionOk = (
        bool(getattr(facts, "vision", False))
        and _envAvailable(env, "vision")
        and _envAvailable(env, "screenshot")
    )
    semanticOk = _envAvailable(env, "uia") or _envAvailable(env, "aria")
    if not visionOk and not semanticOk:
        return ()
    if allowCoords is False:
        visionOk = False
    allowed = set(SEMANTIC_ACTIONS)
    if visionOk:
        allowed |= set(VISION_ONLY_ACTIONS)
    return tuple(action for action in FAST_ACTION_ORDER if action in allowed)


def _defaultCapabilityStates() -> Dict[str, str]:
    states: Dict[str, str] = {}
    try:
        from neurova.computer_use import capability_state
    except Exception:  # noqa: BLE001
        return {axis: "unknown" for axis in ("screenshot", "input", "uia", "aria", "vision")}
    for axis in ("screenshot", "input", "uia", "aria", "vision"):
        try:
            states[axis] = capability_state.reading(axis).state
        except Exception:  # noqa: BLE001 - 探测失败是读数（未知保守）
            states[axis] = capability_state.CAP_UNKNOWN
    return states


# ── 自动断路器：(tenant, model) 滚动样本 ──────────────────────────────


def _breakerKey(tenantId: str, model: str) -> Tuple[str, str]:
    return (str(tenantId or ""), str(model or ""))


_BREAKERS: Dict[Tuple[str, str], Dict[str, Any]] = {}
_BREAKER_LOCK = threading.RLock()


def _newBreaker() -> Dict[str, Any]:
    return {"samples": deque(maxlen=CIRCUIT_WINDOW), "openUntil": 0.0, "openedAt": 0.0}


def recordFastOutcome(
    tenantId: str,
    model: str,
    *,
    success: bool,
    unverified: bool = False,
    latencyMs: Optional[float] = None,
) -> Dict[str, Any]:
    """登记一次 fast 批执行结果并更新断路器（自动降级/恢复的输入）。"""
    now = _CLOCK()
    key = _breakerKey(tenantId, model)
    with _BREAKER_LOCK:
        breaker = _BREAKERS.setdefault(key, _newBreaker())
        state = _stateOf(breaker, now)
        sample = {
            "ok": bool(success),
            "unverified": bool(unverified),
            "latencyMs": float(latencyMs) if latencyMs is not None else None,
            "ts": now,
        }
        if state == "half_open":
            # 冷却后首次重试：成功恢复、失败立刻重新打开
            breaker["samples"].clear()
            breaker["samples"].append(sample)
            if sample["ok"] and not sample["unverified"]:
                breaker["openUntil"] = 0.0
                breaker["openedAt"] = 0.0
            else:
                breaker["openUntil"] = now + CIRCUIT_COOLDOWN_SECONDS
                breaker["openedAt"] = now
            return _snapshotOf(breaker, now, state)
        breaker["samples"].append(sample)
        if state == "open":
            return _snapshotOf(breaker, now, state)
        samples = list(breaker["samples"])
        if len(samples) >= CIRCUIT_MIN_SAMPLES:
            failures = sum(1 for s in samples if not s["ok"]) / len(samples)
            unverifiedRate = sum(1 for s in samples if s["unverified"]) / len(samples)
            if failures >= CIRCUIT_FAILURE_RATE_THRESHOLD or unverifiedRate >= CIRCUIT_UNVERIFIED_RATE_THRESHOLD:
                breaker["openUntil"] = now + CIRCUIT_COOLDOWN_SECONDS
                breaker["openedAt"] = now
                return _snapshotOf(breaker, now, "open")
        return _snapshotOf(breaker, now, state)


def _stateOf(breaker: Dict[str, Any], now: float) -> str:
    if breaker["openUntil"] <= 0:
        return "closed"
    return "open" if now < breaker["openUntil"] else "half_open"


def _snapshotOf(breaker: Dict[str, Any], now: float, state: str) -> Dict[str, Any]:
    samples = list(breaker["samples"])
    count = len(samples)
    failures = sum(1 for s in samples if not s["ok"])
    unverified = sum(1 for s in samples if s["unverified"])
    latencyValues = [s["latencyMs"] for s in samples if s.get("latencyMs") is not None]
    remaining = max(0.0, float(breaker["openUntil"]) - now) if state == "open" else 0.0
    return {
        "state": state,
        "samples": count,
        "failure_rate": round(failures / count, 3) if count else 0.0,
        "unverified_rate": round(unverified / count, 3) if count else 0.0,
        "latency_ms_avg": round(sum(latencyValues) / len(latencyValues), 3) if latencyValues else None,
        "cooldown_remaining_seconds": round(remaining, 3) if remaining else 0.0,
    }


def circuitState(tenantId: str, model: str) -> str:
    key = _breakerKey(tenantId, model)
    with _BREAKER_LOCK:
        breaker = _BREAKERS.get(key)
        if not breaker:
            return "closed"
        return _stateOf(breaker, _CLOCK())


def autoCircuitOpen(tenantId: str, model: str) -> bool:
    return circuitState(tenantId, model) == "open"


def circuitSnapshot(tenantId: str, model: str) -> Dict[str, Any]:
    now = _CLOCK()
    key = _breakerKey(tenantId, model)
    with _BREAKER_LOCK:
        breaker = _BREAKERS.get(key)
        if not breaker:
            return {
                "state": "closed",
                "samples": 0,
                "failure_rate": 0.0,
                "unverified_rate": 0.0,
                "latency_ms_avg": None,
                "cooldown_remaining_seconds": 0.0,
            }
        return _snapshotOf(breaker, now, _stateOf(breaker, now))


def resetCircuitForTest() -> None:
    with _BREAKER_LOCK:
        _BREAKERS.clear()


# ── 主判定 ───────────────────────────────────────────────────────────


def _profileOf(facts: Any) -> Dict[str, Any]:
    if facts is None:
        return {}
    asDict = getattr(facts, "asDict", None)
    return dict(asDict()) if callable(asDict) else {}


def _factsNeedProbe(facts: Any) -> bool:
    evidence = getattr(facts, "evidence", None) or {}
    capsSource = str(evidence.get("capabilities") or "")
    contextSource = str(evidence.get("context_window") or "")
    return capsSource != "metadata" or contextSource in ("unknown", "")


def _decideCandidate(
    facts: Any,
    envStates: Mapping[str, Any],
    requested: str,
    tenantId: str,
    *,
    circuitOpen: bool,
) -> ComputerUseModeDecision:
    profile = _profileOf(facts)
    model = str(getattr(facts, "model", "") or "")
    if facts is None:
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="model_unresolved",
            requested=requested, profile=profile,
        )
    if not bool(getattr(facts, "tool_use", False)) is True:
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="model_without_tool_use",
            requested=requested, profile=profile,
        )
    maxFollowups, allowCoordsByContext = fastLimitsForContext(
        getattr(facts, "context_window", None)
    )
    if requested == "force_fast":
        # 强制档（测试/运维）：工具能力真即可，不受环境三态阻碍；动作面按模型画像
        forced = list(SEMANTIC_ACTIONS)
        if bool(getattr(facts, "vision", False)):
            forced = list(FAST_ACTION_ORDER)
        return ComputerUseModeDecision(
            mode=MODE_FAST, eligible=True, reason="force_fast_requested",
            requested=requested, profile=profile,
            fast_actions=tuple(forced), max_followups=maxFollowups,
            allow_coords=bool(getattr(facts, "vision", False)) and allowCoordsByContext,
        )
    coordsAllowed = (
        bool(getattr(facts, "vision", False))
        and allowCoordsByContext
        and _envAvailable(envStates, "vision")
        and _envAvailable(envStates, "screenshot")
        and _envAvailable(envStates, "input")
    )
    actions = fastActionSet(facts, envStates, allowCoords=coordsAllowed)
    if circuitOpen:
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="auto_circuit_open",
            requested=requested, profile=profile, max_followups=maxFollowups,
            circuit_open=True,
        )
    if not actions:
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="environment_capability_missing",
            requested=requested, profile=profile, max_followups=maxFollowups,
        )
    reason = "fast_vision_ready" if coordsAllowed else "fast_semantic_ready"
    return ComputerUseModeDecision(
        mode=MODE_FAST, eligible=True, reason=reason,
        requested=requested, profile=profile, fast_actions=actions,
        max_followups=maxFollowups, allow_coords=coordsAllowed,
    )


def resolveComputerUseMode(
    *,
    agent: Any = None,
    scope: Optional[str] = None,
    tenantId: str = "",
    facts: Any = None,
    modelRef: Any = None,
    capabilityReader: Optional[Callable[[], Mapping[str, Any]]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    probeScheduler: Optional[Callable[[Any], Any]] = None,
    circuitReader: Optional[Callable[[str, str], bool]] = None,
) -> ComputerUseModeDecision:
    """本次请求的电脑操控模式判定（纯函数为主，外部事实均可注入替身）。"""
    requested = requestedMode(settings=settings, env=env)
    if inLocalCommandScope():
        if requested == "off":
            return ComputerUseModeDecision(
                mode=MODE_SLOW, eligible=False, reason="config_off", requested=requested,
            )
        return ComputerUseModeDecision(
            mode=MODE_FAST, eligible=True, reason=LOCAL_COMMAND_REASON,
            requested="local", profile={}, fast_actions=_LOCAL_COMMAND_ACTIONS,
            max_followups=0, allow_coords=False,
        )
    profile = _profileOf(facts)

    if requested in ("off", "force_slow"):
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="config_off",
            requested=requested, profile=profile,
        )

    ref = modelRef
    if facts is None:
        from neurova.llm import model_facts

        if ref is None:
            ref = model_facts.resolveActiveModel(agent, scope=scope, needsTools=True)
        if ref is not None:
            facts = model_facts.modelCapabilityFacts(ref)
        profile = _profileOf(facts)

    if facts is None:
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False, reason="model_unresolved",
            requested=requested, profile=profile,
        )

    if requested != "force_fast" and _factsNeedProbe(facts):
        scheduler = probeScheduler
        if scheduler is None:
            from neurova.llm import model_facts

            scheduler = model_facts.scheduleCapabilityProbe
        try:
            targetRef = ref
            if targetRef is None:
                from neurova.llm.model_facts import ModelRef

                targetRef = ModelRef(
                    str(getattr(facts, "provider_id", "") or ""),
                    str(getattr(facts, "model", "") or ""),
                    "facts",
                )
            scheduler(targetRef)
        except Exception:  # noqa: BLE001 - 探测排队失败不阻断判定（保守 slow 仍成立）
            pass

    envStates = dict(capabilityReader() if capabilityReader is not None else _defaultCapabilityStates())
    model = str(getattr(facts, "model", "") or "")
    openCheck = circuitReader or autoCircuitOpen
    try:
        circuitOpen = bool(openCheck(tenantId, model))
    except Exception:  # noqa: BLE001 - 断路器读失败按未打开（有 env kill switch 兜底）
        circuitOpen = False

    candidate = _decideCandidate(
        facts, envStates, "auto" if requested in ("auto", "shadow") else requested,
        tenantId, circuitOpen=circuitOpen,
    )
    if requested == "shadow":
        return ComputerUseModeDecision(
            mode=MODE_SLOW, eligible=False,
            reason=f"shadow_candidate_{candidate.mode}",
            requested=requested, profile=profile,
            fast_actions=candidate.fast_actions,
            max_followups=candidate.max_followups,
            allow_coords=candidate.allow_coords,
            circuit_open=candidate.circuit_open,
            candidate_mode=candidate.mode,
        )
    return candidate


def statusBlock(
    *,
    agent: Any = None,
    scope: Optional[str] = None,
    tenantId: str = "",
    facts: Any = None,
    capabilityReader: Optional[Callable[[], Mapping[str, Any]]] = None,
    settings: Optional[Mapping[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    probeScheduler: Optional[Callable[[Any], Any]] = None,
) -> Dict[str, Any]:
    """`computer_status` 的只读模式块（`computer_use_mode`，无密钥/内部配置）。"""
    decision = resolveComputerUseMode(
        agent=agent, scope=scope, tenantId=tenantId, facts=facts,
        capabilityReader=capabilityReader, settings=settings, env=env,
        probeScheduler=probeScheduler,
    )
    model = str(getattr(facts, "model", "") or "") if facts is not None else ""
    if not model:
        model = str((decision.profile or {}).get("model") or "")
    return {
        "mode": decision.mode,
        "eligible": decision.eligible,
        "reason": decision.reason,
        "requested": decision.requested,
        "profile": dict(decision.profile),
        "fast_action_set": list(decision.fast_actions),
        "max_followups": decision.max_followups,
        "allow_coords": decision.allow_coords,
        "circuit_breaker": circuitSnapshot(tenantId, model),
    }
