# -*- coding: utf-8 -*-
"""快模批次契约与校验（A2/A3 共用纯逻辑，无 I/O）。

## 单一事实源（R6）

- `FAST_ACTIONS`：快模动作 → 既有工具名 / 动作类（pointer/typing/single）/
  参数白名单 / 是否坐标锚点。`fast_tool_manifest` 从本表派生 schema 与投影，
  A3 的 `SharedStepExecutor` 也从本表解析既有执行体方法——全仓没有第二份映射。
- 上下文限额常量来自 `mode_resolver`（`MAX_FOLLOWUPS_CAP=7`、`MAX_TOTAL_ACTIONS=8`、
  `MAX_BATCH_TEXT_CHARS=5000`），本模块不再写第二份字面量。

## 结构安全（把风险变成"不可表达"）

快模入口只有 **单锚点 `anchor` + 同焦点键盘 `followups`**：
- `pointer` 锚点（click/click_element/click_mark/click_text/scroll/drag）只允许
 空或单个 `wait` followup——杜绝"点击后焦点已变仍继续键入"；
- `single` 锚点（set_value/wait/open）不允许任何 followup；
- `typing` 锚点（type/paste/key）只允许同焦点键盘尾链（type/key/paste/wait），
  数量由 A1 按模型上下文自动缩放（上限 7）；
- 坐标锚点（click/click_mark/drag，或带坐标的 scroll）必须携带 fresh `frame_id`；
- 任一步非法 → **整批零执行**（错误携带既有拒绝码 `missing_params` /
  `unsupported_method` / `stale_frame`，**不新增拒绝码**）。
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.computer_use.mode_resolver import (
    FAST_ACTION_ORDER,
    MAX_BATCH_TEXT_CHARS,
    MAX_FOLLOWUPS_CAP,
    MAX_TOTAL_ACTIONS,
)

__all__ = [
    "FAST_ACTIONS",
    "MAX_FOLLOWUPS_CAP",
    "MAX_TOTAL_ACTIONS",
    "MAX_BATCH_TEXT_CHARS",
    "MAX_FAST_CALLS_PER_TURN",
    "MAX_FAST_STEPS_PER_TURN",
    "LOOK_ONLY_NOTICE_THRESHOLD",
    "REPEATED_FAILURE_NOTICE_THRESHOLD",
    "FAST_DECIDER_TIMEOUT_S",
    "FAST_DECIDER_MAX_CALLS_PER_TURN",
    "LOOK_ONLY_NOTICE",
    "REPEATED_FAILURE_NOTICE",
    "FastPlanError",
    "FastStep",
    "FastPlan",
    "validateFastPlan",
    "inFastBatch",
    "fastBatchScope",
]

#: B2 长程任务轻量护栏阈值（单源；不新增配置系统，回滚走 NEUROVA_CU_TASK_STATE=off）
MAX_FAST_CALLS_PER_TURN = 8
MAX_FAST_STEPS_PER_TURN = 32
LOOK_ONLY_NOTICE_THRESHOLD = 3
REPEATED_FAILURE_NOTICE_THRESHOLD = 2
FAST_DECIDER_TIMEOUT_S = 2.0
FAST_DECIDER_MAX_CALLS_PER_TURN = 2
LOOK_ONLY_NOTICE = (
    "连续多次仅观察未执行动作：请基于当前观察执行具体动作或完成核验，"
    "避免继续空转；需要更多事实时先说明目标再观察"
)
REPEATED_FAILURE_NOTICE = (
    "同一动作已重复失败：不要重放，先重新观察并换策略或换工具；"
    "完成前用 computer_verify 清账"
)

#: 快批执行期标记（ContextVar）：嵌套步骤执行体在批内不各自补拍刷新，
#: 由外层 computer_fast 批末统一刷新一次（避免逐步 0.5s 叠加与重复截图）。
_IN_FAST_BATCH: contextvars.ContextVar = contextvars.ContextVar(
    "neurova_cu_in_fast_batch", default=False
)


def inFastBatch() -> bool:
    return bool(_IN_FAST_BATCH.get())


@contextlib.contextmanager
def fastBatchScope():
    token = _IN_FAST_BATCH.set(True)
    try:
        yield
    finally:
        _IN_FAST_BATCH.reset(token)

#: 快模 12 类安全动作的唯一映射表（action → 既有工具 + 分类 + 白名单参数）。
#: `requires_frame`：坐标/SOM 锚点必须携带 fresh frame_id（scroll 仅带 x/y 时要求）。
FAST_ACTIONS: Dict[str, Dict[str, Any]] = {
    # ── pointer 类 ───────────────────────────────────────────────
    "click": {"tool": "computer_click", "class": "pointer",
              "params": ("x", "y", "button"), "requires_frame": True},
    "click_element": {"tool": "computer_click_element", "class": "pointer",
                      "params": ("index", "runtime_id", "window_title", "button",
                                 "generation", "surface_hwnd"),
                      "requires_frame": False},
    "click_mark": {"tool": "computer_click_mark", "class": "pointer",
                   "params": ("index", "button"), "requires_frame": True},
    "click_text": {"tool": "computer_click_text", "class": "pointer",
                   "params": ("text", "exact", "ignore_case", "match_index", "button"),
                   "requires_frame": False},
    "scroll": {"tool": "computer_scroll", "class": "pointer",
               "params": ("scroll_x", "scroll_y", "x", "y"),
               "requires_frame": False},
    "drag": {"tool": "computer_drag", "class": "pointer",
             "params": ("start_x", "start_y", "end_x", "end_y", "duration", "button"),
             "requires_frame": True},
    # ── typing 类（同焦点键盘尾链）──────────────────────────────
    "type": {"tool": "computer_type", "class": "typing",
             "params": ("text", "interval"), "requires_frame": False},
    "paste": {"tool": "computer_paste", "class": "typing",
              "params": ("text",), "requires_frame": False},
    "key": {"tool": "computer_key", "class": "typing",
            "params": ("key", "repeat", "interval"), "requires_frame": False},
    # ── single 类（执行后即结束，无 followup）─────────────────────
    "set_value": {"tool": "computer_set_value", "class": "single",
                  "params": ("value", "index", "runtime_id", "window_title",
                             "generation", "surface_hwnd"),
                  "requires_frame": False},
    "wait": {"tool": "computer_wait", "class": "single",
             "params": ("condition", "stable_ms", "timeout_ms", "region",
                        "poll_interval_ms"),
             "requires_frame": False},
    "open": {"tool": "computer_launch_app", "class": "single",
             "params": ("name", "executable", "args", "cwd"),
             "requires_frame": False},
}

assert tuple(FAST_ACTIONS) == tuple(FAST_ACTION_ORDER)  # 表与模式解析动作序同源

#: 坐标/SOM 锚点（必须带 fresh frame_id）
_COORD_ANCHOR_ACTIONS = frozenset({"click", "click_mark", "drag"})
#: followup 允许的动作（仅同焦点键盘链 + wait）
_FOLLOWUP_ALLOWED = frozenset({"type", "paste", "key", "wait"})


class FastPlanError(ValueError):
    """快批计划非法（整批零执行；只带既有拒绝码，不新增拒绝码词）。"""

    def __init__(
        self,
        message: str,
        *,
        refusal_code: str = "missing_params",
        anchor: bool = False,
        followup_index: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.refusal_code = refusal_code
        self.anchor = anchor
        self.followup_index = followup_index
        if anchor:
            self.step_index = 0
        elif followup_index is not None:
            self.step_index = int(followup_index) + 1
        else:
            self.step_index = None


@dataclass(frozen=True)
class FastStep:
    index: int
    role: str
    action: str
    tool: str
    params: Dict[str, Any]
    action_class: str
    requires_frame: bool

    def asDict(self) -> Dict[str, Any]:
        return {"action": self.action, **self.params}


@dataclass(frozen=True)
class FastPlan:
    frame_id: str
    anchor: FastStep
    followups: Tuple[FastStep, ...]
    digest: str
    max_followups: int
    text_chars: int = 0

    def steps(self) -> Tuple[FastStep, ...]:
        return (self.anchor, *self.followups)

    def total_steps(self) -> int:
        return 1 + len(self.followups)


def _isNumber(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _nonEmptyString(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validateStepFields(
    action: str,
    obj: Dict[str, Any],
    *,
    anchor: bool,
    followupIndex: Optional[int],
) -> Dict[str, Any]:
    """按动作校验必填/语义字段并返回经既有归一器处理过的工具参数。"""
    from neurova.tool_layers.computer_tools import normalize_computer_params

    spec = FAST_ACTIONS[action]
    tool = spec["tool"]
    stepParams = {k: v for k, v in obj.items() if k != "action"}
    try:
        normalized = normalize_computer_params(tool, stepParams)
    except ValueError as exc:
        raise FastPlanError(
            str(exc), refusal_code="missing_params",
            anchor=anchor, followup_index=followupIndex,
        ) from exc

    def fail(msg: str, code: str = "missing_params") -> None:
        raise FastPlanError(msg, refusal_code=code, anchor=anchor, followup_index=followupIndex)

    if action == "click":
        if "x" not in normalized or "y" not in normalized:
            fail("click 需要 x, y 坐标")
        if not (_isNumber(normalized.get("x")) and _isNumber(normalized.get("y"))):
            fail("click 坐标必须为数值")
    elif action == "click_element":
        if normalized.get("index") is None and not _nonEmptyString(normalized.get("runtime_id")):
            fail("click_element 需要 index 或 runtime_id")
    elif action == "click_mark":
        if normalized.get("index") is None:
            fail("click_mark 需要 index")
    elif action == "click_text":
        if not _nonEmptyString(normalized.get("text")):
            fail("click_text 需要 text")
    elif action == "scroll":
        if "scroll_x" not in normalized and "scroll_y" not in normalized:
            fail("scroll 需要 scroll_x 或 scroll_y")
        if ("x" in normalized) != ("y" in normalized):
            fail("scroll 携带坐标时 x/y 必须成对")
    elif action == "drag":
        for key in ("start_x", "start_y", "end_x", "end_y"):
            if key not in normalized or not _isNumber(normalized.get(key)):
                fail(f"drag 需要数值坐标 {key}")
    elif action == "type":
        if not _nonEmptyString(normalized.get("text")):
            fail("type 需要非空 text")
    elif action == "paste":
        if not _nonEmptyString(normalized.get("text")):
            fail("paste 需要非空 text")
    elif action == "key":
        if not _nonEmptyString(normalized.get("key")):
            fail("key 需要非空 key")
    elif action == "set_value":
        if "value" not in normalized or normalized.get("value") is None:
            fail("set_value 需要 value")
        if normalized.get("index") is None and not _nonEmptyString(normalized.get("runtime_id")):
            fail("set_value 需要 index 或 runtime_id")
    elif action == "wait":
        if str(normalized.get("condition") or "") not in ("changed", "stable"):
            fail("wait 需要 condition=changed|stable")
    elif action == "open":
        name = normalized.get("name")
        executable = normalized.get("executable")
        if bool(name) == bool(executable):
            fail("open 需要 name 与 executable 二选一")
    return normalized


def _charCount(action: str, params: Dict[str, Any]) -> int:
    if action in ("type", "paste"):
        return len(str(params.get("text") or ""))
    if action == "set_value":
        return len(str(params.get("value") or ""))
    return 0


def _canonicalDigest(
    frameId: str, anchor: FastStep, followups: Tuple[FastStep, ...]
) -> str:
    payload = {
        "frame_id": frameId,
        "anchor": anchor.asDict(),
        "followups": [step.asDict() for step in followups],
    }
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _defaultFrameChecker(sessionKey: str, frameId: str) -> Tuple[bool, str]:
    from neurova.computer_use import frame_registry

    return frame_registry.checkFresh(sessionKey, frameId)


def validateFastPlan(
    params: Any,
    *,
    frame_id_checker: Optional[Callable[[str, str], Tuple[bool, str]]] = None,
    sessionKey: str = "",
    maxFollowups: Optional[int] = None,
) -> FastPlan:
    """严格按 `anchor + followups` 形状校验整批（任一项非法 → 整批零执行）。"""
    if not isinstance(params, dict):
        raise FastPlanError("computer_fast 参数必须为对象", refusal_code="missing_params")
    extraTop = set(params) - {"frame_id", "anchor", "followups"}
    if extraTop:
        raise FastPlanError(
            f"未知参数 {sorted(extraTop)}（computer_fast 只接受 frame_id/anchor/followups）",
            refusal_code="missing_params",
        )

    frameId = str(params.get("frame_id") or "").strip()
    anchorObj = params.get("anchor")
    if not isinstance(anchorObj, dict) or not isinstance(anchorObj.get("action"), str):
        raise FastPlanError(
            "anchor 必须是单个动作对象（含 action 字段；不支持多锚点/steps）",
            refusal_code="missing_params", anchor=True,
        )
    anchorAction = str(anchorObj.get("action")).strip()
    anchorSpec = FAST_ACTIONS.get(anchorAction)
    if anchorSpec is None:
        raise FastPlanError(
            f"未知快模动作 {anchorAction!r}（允许 {sorted(FAST_ACTIONS)}）",
            refusal_code="unsupported_method", anchor=True,
        )
    allowedAnchorKeys = {"action", *anchorSpec["params"]}
    unknownAnchorKeys = set(anchorObj) - allowedAnchorKeys
    if unknownAnchorKeys:
        raise FastPlanError(
            f"anchor 未知参数 {sorted(unknownAnchorKeys)}（{anchorAction} 只接受 {sorted(allowedAnchorKeys)}）",
            refusal_code="missing_params", anchor=True,
        )
    anchorParams = _validateStepFields(
        anchorAction, anchorObj, anchor=True, followupIndex=None
    )

    followupsRaw = params.get("followups")
    if followupsRaw is None:
        followupsRaw = []
    if not isinstance(followupsRaw, list):
        raise FastPlanError(
            "followups 必须为动作数组", refusal_code="missing_params"
        )
    effectiveMax = MAX_FOLLOWUPS_CAP if maxFollowups is None else max(
        0, min(int(maxFollowups), MAX_FOLLOWUPS_CAP)
    )
    if len(followupsRaw) > effectiveMax:
        raise FastPlanError(
            f"followups 数量 {len(followupsRaw)} 超出上下文自适应上限 {effectiveMax}",
            refusal_code="missing_params", anchor=False, followup_index=effectiveMax,
        )
    if 1 + len(followupsRaw) > MAX_TOTAL_ACTIONS:
        raise FastPlanError(
            f"总动作数超过绝对上限 {MAX_TOTAL_ACTIONS}", refusal_code="missing_params"
        )

    anchorClass = anchorSpec["class"]
    if anchorClass == "single" and followupsRaw:
        raise FastPlanError(
            "single 锚点（set_value/wait/open）不允许 followups",
            refusal_code="unsupported_method", followup_index=0,
        )
    if anchorClass == "pointer" and followupsRaw:
        if len(followupsRaw) > 1 or (followupsRaw[0].get("action") if isinstance(followupsRaw[0], dict) else None) != "wait":
            raise FastPlanError(
                "pointer 锚点只允许空 followups 或单个 wait（禁止点击后再键入/按键）",
                refusal_code="unsupported_method", followup_index=0,
            )

    follows: List[FastStep] = []
    textChars = _charCount(anchorAction, anchorParams)
    for idx, item in enumerate(followupsRaw):
        if not isinstance(item, dict) or not isinstance(item.get("action"), str):
            raise FastPlanError(
                f"followup[{idx}] 必须是单个动作对象",
                refusal_code="missing_params", followup_index=idx,
            )
        action = str(item.get("action")).strip()
        spec = FAST_ACTIONS.get(action)
        if spec is None:
            raise FastPlanError(
                f"followup[{idx}] 未知动作 {action!r}",
                refusal_code="unsupported_method", followup_index=idx,
            )
        if action not in _FOLLOWUP_ALLOWED:
            raise FastPlanError(
                f"followup[{idx}] 动作 {action!r} 不允许作为尾链（仅 type/key/paste/wait）",
                refusal_code="unsupported_method", followup_index=idx,
            )
        allowed = {"action", *spec["params"]}
        unknown = set(item) - allowed
        if unknown:
            raise FastPlanError(
                f"followup[{idx}] 未知参数 {sorted(unknown)}",
                refusal_code="missing_params", followup_index=idx,
            )
        stepParams = _validateStepFields(
            action, item, anchor=False, followupIndex=idx
        )
        textChars += _charCount(action, stepParams)
        follows.append(
            FastStep(
                index=idx + 1,
                role="followup",
                action=action,
                tool=spec["tool"],
                params=stepParams,
                action_class=spec["class"],
                requires_frame=False,
            )
        )

    if textChars > MAX_BATCH_TEXT_CHARS:
        raise FastPlanError(
            f"整批文本 {textChars} 字符超过上限 {MAX_BATCH_TEXT_CHARS}",
            refusal_code="missing_params",
        )

    requiresFrame = bool(anchorSpec.get("requires_frame")) or (
        anchorAction == "scroll" and ("x" in anchorParams or "y" in anchorParams)
    )
    if requiresFrame:
        if not frameId:
            raise FastPlanError(
                "坐标锚点必须携带 fresh frame_id（先 computer_screenshot / computer_som_snapshot）",
                refusal_code="stale_frame", anchor=True,
            )
        checker = frame_id_checker or _defaultFrameChecker
        ok, why = checker(sessionKey, frameId)
        if not ok:
            raise FastPlanError(
                "观测帧已过期或未知（画面可能已变化）——请先重新观察再批量动作",
                refusal_code=why if why in ("stale_frame",) else "stale_frame",
                anchor=True,
            )

    anchorStep = FastStep(
        index=0,
        role="anchor",
        action=anchorAction,
        tool=anchorSpec["tool"],
        params=anchorParams,
        action_class=anchorClass,
        requires_frame=requiresFrame,
    )
    followTuple = tuple(follows)
    digest = _canonicalDigest(frameId, anchorStep, followTuple)
    return FastPlan(
        frame_id=frameId,
        anchor=anchorStep,
        followups=followTuple,
        digest=digest,
        max_followups=effectiveMax,
        text_chars=textChars,
    )
