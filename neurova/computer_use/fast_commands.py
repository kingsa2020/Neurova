# -*- coding: utf-8 -*-
"""本地零模型电脑命令（B1）——输入边界自动拦截，不进模型工具 schema。

## 白名单文法（中/英首批）

只产出 A2 的 `{"anchor": {...}, "followups": []}` 单锚点形态，绝不产出
click/open/坐标动作或任何 shell/ssh 入口；未命中严格返回 `None`（不猜意图，
原样进入模型路径）。覆盖命令：

- 滚动：`scroll up|down [N|a bit|a little]` / `向上滚动|向下滚动 [N|一点|一下]`
  （N 1..20，缺省 3；向上为正、向下为负，经既有 scroll 语义）；
- 标签页：`next tab` / `previous tab` / `prev tab` / 中文标签页切换；
- 缩放：`zoom in|out|reset`（`ctrl+=` / `ctrl+-` / `ctrl+0`）/ `放大|缩小|重置缩放`；
- 方向/翻页键：`up|down|left|right|page up|page down|home|end`
  及中文键名；
- 任意组合键：`press <chord>` / `按 <chord>` / `按下 <chord>`——每段经既有
  `KEY_ALIASES` 归一并按 pyautogui 键表校验（单源 `normalizeKeyChord`），
  表外键/空段直接 `None`；
- 文本：`type <literal>` / `输入 <literal>` / `键入 <literal>`——文本只作为
  `computer_type` 的 `text` 参数（绝不拼 shell）；空文本/超上限返回 `None`；
- 等待：`wait` / `等待` → `computer_wait(condition="stable")`。

## 入口与治理

`executeLocalCommand(executor, text, ...)` 命中后进入 `mode_resolver.localCommandScope()`，
经既有 `ToolExecutor.execute("computer_fast", ...)` → `validateFastPlan` →
`DesktopAuthorizer`（风险门/审批/沙箱）→ `step_executor.runFastPlan`（取消/暂停/在场/审计），
零模型调用。回滚开关 `NEUROVA_CU_LOCAL_COMMANDS=off`；`NEUROVA_CU_MODE=off` kill
switch 下也不拦截（原样交给模型路径）。REST 受控面走同一函数（`/api/v1/computer/command`）。
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from neurova.computer_use import action_result as _ar
from neurova.computer_use.mode_resolver import MAX_BATCH_TEXT_CHARS

__all__ = [
    "LOCAL_COMMANDS_ENV",
    "MAX_SCROLL_CLICKS",
    "DEFAULT_SCROLL_CLICKS",
    "localCommandsEnabled",
    "parseFastCommand",
    "executeLocalCommand",
    "formatLocalCommandReply",
]

LOCAL_COMMANDS_ENV = "NEUROVA_CU_LOCAL_COMMANDS"
MAX_SCROLL_CLICKS = 20
DEFAULT_SCROLL_CLICKS = 3

_SCROLL_EN = re.compile(
    r"^scroll\s+(up|down)(?:\s+(a\s+bit|a\s+little|bit|little|(\d{1,2})))?$",
    re.IGNORECASE,
)
_SCROLL_ZH = re.compile(
    r"^(向上|向下)滚动(?:\s*(\d{1,2})|\s*(一点|一下))?$"
)
_PRESS_EN = re.compile(r"^press\s+(\S+)$", re.IGNORECASE)
_PRESS_ZH = re.compile(r"^(?:按下|按|按键)\s+(\S+)$")
_TYPE_EN = re.compile(r"^type[ \t]+([^ \t\r\n][^\r\n]*)$", re.IGNORECASE)
_TYPE_ZH = re.compile(r"^(?:输入|键入)[ \t]+([^ \t\r\n][^\r\n]*)$")

_TAB_MAP: Dict[str, str] = {
    "next tab": "ctrl+tab",
    "previous tab": "ctrl+shift+tab",
    "prev tab": "ctrl+shift+tab",
    "下一个标签页": "ctrl+tab",
    "下一个标签": "ctrl+tab",
    "下一标签页": "ctrl+tab",
    "上一标签页": "ctrl+shift+tab",
    "上一个标签页": "ctrl+shift+tab",
    "上一个标签": "ctrl+shift+tab",
    "上一标签": "ctrl+shift+tab",
}

_ZOOM_MAP: Dict[str, str] = {
    "zoom in": "ctrl+=",
    "zoom out": "ctrl+-",
    "zoom reset": "ctrl+0",
    "reset zoom": "ctrl+0",
    "放大": "ctrl+=",
    "缩小": "ctrl+-",
    "重置缩放": "ctrl+0",
    "恢复缩放": "ctrl+0",
}

_KEY_MAP: Dict[str, str] = {
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "page up": "pageup",
    "pageup": "pageup",
    "pgup": "pageup",
    "page down": "pagedown",
    "pagedown": "pagedown",
    "pgdn": "pagedown",
    "home": "home",
    "end": "end",
    "向上键": "up",
    "向下键": "down",
    "向左键": "left",
    "向右键": "right",
    "向上翻页": "pageup",
    "向下翻页": "pagedown",
    "上一页": "pageup",
    "下一页": "pagedown",
}

_WAIT_WORDS = frozenset({"wait", "等待"})


def localCommandsEnabled() -> bool:
    """本地命令自动拦截开关（缺省开；`off/false/0/no` 回退到模型路径）。"""
    raw = str(os.environ.get(LOCAL_COMMANDS_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _plan(anchor: Dict[str, Any]) -> Dict[str, Any]:
    return {"anchor": anchor, "followups": []}


def _keyPlan(rawKey: str) -> Optional[Dict[str, Any]]:
    """按键计划：经既有 `normalizeKeyChord` 归一与键表校验，表外返回 None。"""
    from neurova.computer_use import normalizeKeyChord

    names = normalizeKeyChord(rawKey)
    if not names or len(names) > 4:
        return None
    return _plan({"action": "key", "key": "+".join(names)})


def _scrollClicks(raw: Optional[str]) -> Optional[int]:
    if raw is None:
        return DEFAULT_SCROLL_CLICKS
    try:
        clicks = int(raw)
    except (TypeError, ValueError):
        return None
    return clicks if 1 <= clicks <= MAX_SCROLL_CLICKS else None


def parseFastCommand(text: Any) -> Optional[Dict[str, Any]]:
    """解析受支持的本地电脑命令；未命中/歧义/越界严格返回 None。"""
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw:
        return None
    # 文本命令保留原文（大小写/内部空格）；其余命令按空白折叠并小写比较
    typeMatch = _TYPE_EN.fullmatch(raw) or _TYPE_ZH.fullmatch(raw)
    if typeMatch:
        literal = typeMatch.group(1)
        if not literal or len(literal) > MAX_BATCH_TEXT_CHARS:
            return None
        return _plan({"action": "type", "text": literal})

    cmd = " ".join(raw.split())
    lowered = cmd.lower()

    if lowered in _WAIT_WORDS:
        return _plan({"action": "wait", "condition": "stable"})

    scrollEn = _SCROLL_EN.fullmatch(cmd)
    if scrollEn:
        direction, modifier, digits = scrollEn.group(1).lower(), scrollEn.group(2), scrollEn.group(3)
        if modifier and not digits:
            clicks: Optional[int] = 1 if modifier.lower() in (
                "a bit", "a little", "bit", "little"
            ) else None
        else:
            clicks = _scrollClicks(digits)
        if clicks is None:
            return None
        signed = clicks if direction == "up" else -clicks
        return _plan({"action": "scroll", "scroll_y": signed})

    scrollZh = _SCROLL_ZH.fullmatch(cmd)
    if scrollZh:
        direction, digits, modifier = scrollZh.group(1), scrollZh.group(2), scrollZh.group(3)
        clicks = 1 if modifier else _scrollClicks(digits)
        if clicks is None:
            return None
        signed = clicks if direction == "向上" else -clicks
        return _plan({"action": "scroll", "scroll_y": signed})

    keyName = _TAB_MAP.get(lowered)
    if keyName is not None:
        return _keyPlan(keyName)
    keyName = _ZOOM_MAP.get(lowered)
    if keyName is not None:
        return _keyPlan(keyName)
    keyName = _KEY_MAP.get(lowered)
    if keyName is not None:
        return _keyPlan(keyName)

    pressEn = _PRESS_EN.fullmatch(cmd)
    if pressEn:
        return _keyPlan(pressEn.group(1))
    pressZh = _PRESS_ZH.fullmatch(cmd)
    if pressZh:
        return _keyPlan(pressZh.group(1))
    return None


def formatLocalCommandReply(result: Dict[str, Any], commandText: str = "") -> str:
    """本地命令结果的确定性中文摘要（供聊天/渠道直接作为回复，零模型）。"""
    text = str(commandText or "").strip()
    if not isinstance(result, dict):
        return f"⚡ 本地命令已处理（零模型）：{text}"
    if result.get("pending_approval"):
        return (
            f"⏸ 本地命令待用户批准（零模型）：{text}"
            f"（审批请求 {result.get('approval_id') or '?'}）"
        )
    anchor = result.get("anchor") if isinstance(result.get("anchor"), dict) else {}
    effectAr = anchor.get("action_result") if isinstance(anchor, dict) else None
    effect = str((effectAr or {}).get("effect") or result.get("batch_effect") or "")
    if result.get("success"):
        lines = [f"⚡ 本地命令已执行（零模型）：{text}", f"结果档位：{result.get('completion') or effect}"]
    else:
        lines = [f"⚡ 本地命令未完成（零模型）：{text}", f"结果档位：{result.get('completion') or effect or 'refused'}"]
    if isinstance(effectAr, dict):
        route = effectAr.get("route")
        delivery = effectAr.get("delivery")
        if route:
            detail = f"投递：{route}/{delivery}"
            evidence = effectAr.get("evidence")
            if isinstance(evidence, list) and evidence:
                detail += f"；证据：{','.join(str(item) for item in evidence)}"
            lines.append(detail)
    stopReason = str(result.get("stop_reason") or "")
    if stopReason:
        lines.append(f"停步原因：{stopReason}")
    hint = str(result.get("next_hint") or "")
    if hint:
        lines.append(hint)
    return "\n".join(lines)


async def executeLocalCommand(
    executor: Any,
    text: Any,
    *,
    tenantId: str = "",
    sessionKey: str = "",
    source: str = "chat",
) -> Optional[Dict[str, Any]]:
    """输入边界自动快通道：命中命令 → 零模型经 FastPlan 共享链执行；未命中返回 None。"""
    if not localCommandsEnabled():
        return None
    params = parseFastCommand(text)
    if params is None:
        return None
    from neurova.computer_use import fast_batch as _fb, mode_resolver

    if mode_resolver.requestedMode() == "off":
        return None
    try:
        effectiveSession = sessionKey
        if not effectiveSession and hasattr(executor, "_somSessionKey"):
            effectiveSession = str(executor._somSessionKey() or "")
        _fb.validateFastPlan(params, sessionKey=effectiveSession, maxFollowups=0)
    except _fb.FastPlanError as exc:
        out: Dict[str, Any] = {
            "success": False,
            "error": str(exc),
            "code": exc.refusal_code,
            "step_index": exc.step_index,
            "mode": "fast",
            "mode_reason": "local_command",
        }
        _ar.attach(out, _ar.refused("global_input", exc.refusal_code))
        return out

    with mode_resolver.localCommandScope():
        try:
            result = await executor.execute("computer_fast", params)
        except Exception as exc:  # noqa: BLE001 - 命中后的执行异常如实成拒（不回落模型）
            out = {
                "success": False,
                "error": f"本地命令执行异常: {type(exc).__name__}: {exc}",
                "code": "backend_error",
                "mode": "fast",
                "mode_reason": "local_command",
            }
            _ar.attach(out, _ar.refused("global_input", "backend_error"))
            result = out
    if not isinstance(result, dict):
        out = {
            "success": False,
            "error": "本地命令执行返回非法结果",
            "code": "backend_error",
            "mode": "fast",
            "mode_reason": "local_command",
        }
        _ar.attach(out, _ar.refused("global_input", "backend_error"))
        return out
    result = dict(result)
    result.setdefault("local_command_source", str(source or "chat"))
    return result
