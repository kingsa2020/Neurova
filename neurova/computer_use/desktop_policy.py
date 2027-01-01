# -*- coding: utf-8 -*-
"""声明式桌面策略门（AS-1）——确定性边界，不交给模型判断。

配置单一事实源：`app_settings.advanced.computer_use_policy`（默认空对象=不改变
现有行为），运维/测试可用 `NEUROVA_CU_POLICY_JSON` 覆盖。策略在共享授权器
（慢模 `authorizeSingle` / 快模 `authorizePlan`）与快批逐步派发前复核；策略
指纹在授权凭证上绑定，配置变化即拒绝（须重新授权）。

拒绝原因（11 个，`POLICY_REASONS`）：
- invalid_policy / policy_changed
- app_blocked / app_not_allowed / app_unverifiable
- action_blocked
- region_blocked / region_unverifiable
- url_host_blocked / url_host_unverifiable
- password_manager_protected

观察类工具与清理/停止/释放动作永远绕过策略（不因策略配置挡住恢复路径）。
本模块只做裁决，不发动作、不写桌面、不新建第二套审批系统。
"""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

__all__ = [
    "POLICY_KEY",
    "POLICY_ENV",
    "POLICY_REASONS",
    "loadPolicy",
    "policyFingerprint",
    "evaluateDesktopPolicy",
    "evaluatePlanPolicy",
    "preDispatchGate",
    "isBypassTool",
    "describeActionClass",
]

POLICY_KEY = "computer_use_policy"
POLICY_ENV = "NEUROVA_CU_POLICY_JSON"

POLICY_REASONS = frozenset(
    {
        "invalid_policy",
        "app_blocked",
        "app_not_allowed",
        "app_unverifiable",
        "action_blocked",
        "region_blocked",
        "region_unverifiable",
        "url_host_blocked",
        "url_host_unverifiable",
        "password_manager_protected",
        "policy_changed",
    }
)

_LIST_KEYS = (
    "only_apps",
    "blocked_apps",
    "private_apps",
    "blocked_actions",
    "open_url_hosts",
)

_URL_TOOLS = frozenset({"browser_navigate", "browser_tab_open", "browser_open"})
_POINTER_TOOLS = frozenset(
    {
        "computer_click",
        "computer_click_mark",
        "computer_click_text",
        "computer_click_element",
        "computer_drag",
        "computer_scroll",
    }
)
_TYPING_TOOLS = frozenset(
    {"computer_type", "computer_paste", "computer_key", "computer_set_value"}
)
_CLEANUP_SUFFIXES = ("_close", "_clear", "_release", "_stop", "_cancel")

_PASSWORD_MANAGER_MARKERS = (
    "keepass",
    "1password",
    "bitwarden",
    "lastpass",
    "dashlane",
    "nordpass",
    "proton pass",
    "keeper security",
    "roboform",
    "enpass",
    "credential manager",
    "凭据管理器",
    "密码管理器",
)


def loadPolicy() -> Dict[str, Any]:
    """读取当前策略（env 覆盖优先，其次 app_settings advanced 段）。

    解析失败返回 `{"_invalid": True, "_error": ...}`，由评估口 fail-closed 拒绝。
    """
    raw = os.environ.get(POLICY_ENV)
    if raw is not None and str(raw).strip():
        try:
            parsed = json.loads(raw)
        except Exception as exc:  # noqa: BLE001 - 非法配置如实成拒绝原因
            return {"_invalid": True, "_error": f"策略 JSON 非法: {type(exc).__name__}"}
        if not isinstance(parsed, dict):
            return {"_invalid": True, "_error": "策略必须是 JSON 对象"}
        return parsed
    try:
        from neurova.core.app_settings import get_advanced_settings

        policy = (get_advanced_settings() or {}).get(POLICY_KEY)
    except Exception:  # noqa: BLE001 - 设置读不到按空策略（不误伤既有路径）
        return {}
    if policy is None:
        return {}
    if not isinstance(policy, dict):
        return {"_invalid": True, "_error": "computer_use_policy 必须是对象"}
    return policy


def policyFingerprint(policy: Any) -> str:
    """策略内容指纹（canonical JSON sha256；用于授权后漂移复核）。"""
    try:
        canonical = json.dumps(
            policy if isinstance(policy, dict) else {},
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    except Exception:  # noqa: BLE001 - 不可序列化按无效策略指纹
        canonical = "{}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _stringList(policy: Dict[str, Any], key: str) -> List[str]:
    value = policy.get(key)
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _parseRegion(raw: Any) -> Optional[Tuple[int, int, int, int]]:
    """解析屏蔽区域：`[left, top, right, bottom]` 或 {left,top,right,bottom}/{x,y,width,height}。"""
    if isinstance(raw, dict):
        if {"left", "top", "right", "bottom"} <= set(raw):
            try:
                left, top, right, bottom = (
                    int(raw["left"]), int(raw["top"]), int(raw["right"]), int(raw["bottom"])
                )
            except (TypeError, ValueError):
                return None
        else:
            try:
                x, y = int(raw["x"]), int(raw["y"])
                width = int(raw.get("width", raw.get("w", 0)))
                height = int(raw.get("height", raw.get("h", 0)))
            except (KeyError, TypeError, ValueError):
                return None
            left, top, right, bottom = x, y, x + width, y + height
    elif isinstance(raw, (list, tuple)) and len(raw) == 4:
        try:
            left, top, right, bottom = (int(v) for v in raw)
        except (TypeError, ValueError):
            return None
    else:
        return None
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _validatePolicy(policy: Any) -> Optional[str]:
    if not isinstance(policy, dict):
        return "策略必须是对象"
    if policy.get("_invalid"):
        return str(policy.get("_error") or "策略内容非法")
    for key in _LIST_KEYS:
        value = policy.get(key)
        if value is None:
            continue
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            return f"{key} 必须是字符串数组"
    regions = policy.get("blocked_regions")
    if isinstance(regions, list):
        for item in regions:
            if _parseRegion(item) is None:
                return "blocked_regions 区域格式非法"
    protection = policy.get("password_manager_protection")
    if protection is not None and not isinstance(protection, bool):
        return "password_manager_protection 必须是布尔值"
    hit_test = policy.get("hit_test")
    if hit_test is not None and not isinstance(hit_test, bool) and not isinstance(hit_test, str):
        return "hit_test 必须是布尔值或字符串"
    return None


def isBypassTool(toolName: str) -> bool:
    """观察类与清理/停止/释放动作绕过策略门（恢复路径不得被策略反锁）。"""
    name = str(toolName or "")
    if not name:
        return False
    try:
        from neurova.computer_use import runtime_policy as rp

        if name in rp.desktopReadOnlyTools():
            return True
    except Exception:  # noqa: BLE001 - 声明投影不可读时不走观察旁路
        pass
    try:
        from neurova.builtin_tools import get_builtin_tool_capability

        capability = get_builtin_tool_capability(name)
        if capability is not None and capability.readOnly:
            return True
    except Exception:  # noqa: BLE001
        pass
    return name.endswith(_CLEANUP_SUFFIXES)


def describeActionClass(toolName: str) -> Tuple[str, str]:
    """返回 (动作名, 动作类)：动作类用于 blocked_actions 的粗粒度匹配。"""
    name = str(toolName or "")
    short = name[len("computer_"):] if name.startswith("computer_") else name
    if name in _POINTER_TOOLS:
        return short, "pointer"
    if name in _TYPING_TOOLS:
        return short, "typing"
    if name == "computer_launch_app":
        return "launch", "launch"
    if name == "computer_shell":
        return "shell", "shell"
    if name == "computer_ssh_exec":
        return "ssh", "ssh"
    if name == "computer_window_control":
        return "window", "window"
    if name in _URL_TOOLS:
        return "navigate", "navigate"
    if name.startswith("browser_"):
        return short, "browser"
    if name.startswith("computer_"):
        return short, "action"
    return short, "other"


def _normalizeAppEntry(entry: str) -> str:
    text = str(entry or "").strip().lower().replace("\\", "/")
    base = text.split("/")[-1]
    if base.endswith(".exe"):
        base = base[:-4]
    return base


def _matchesAppToken(token: str, entry: str) -> bool:
    candidate = str(token or "").strip().lower().replace("\\", "/")
    if not candidate:
        return False
    base = candidate.split("/")[-1]
    stem = base[:-4] if base.endswith(".exe") else base
    needle = _normalizeAppEntry(entry)
    if not needle:
        return False
    if needle in (base, stem):
        return True
    # 窗口标题/复合名称（如「无标题 - Notepad」）按子串匹配
    return len(needle) >= 3 and needle in candidate


def _resolveAppTokens(
    toolName: str, params: Dict[str, Any], foregroundTitle: Optional[str]
) -> List[str]:
    tokens: List[str] = []
    if toolName == "computer_launch_app":
        for key in ("executable", "name"):
            value = params.get(key)
            if value:
                text = str(value)
                tokens.append(text)
                base = ntpath.basename(text)
                if base and base != text:
                    tokens.append(base)
        return tokens
    if toolName == "computer_shell":
        return ["shell", "cmd", "powershell", "bash"]
    if toolName == "computer_ssh_exec":
        return ["ssh"]
    if toolName.startswith("browser_"):
        return ["browser"]
    windowTitle = params.get("window_title")
    if isinstance(windowTitle, str) and windowTitle.strip():
        return [windowTitle]
    if foregroundTitle:
        return [str(foregroundTitle)]
    return []


def _urlHost(rawUrl: Any) -> Optional[str]:
    text = str(rawUrl or "").strip()
    if not text:
        return None
    candidate = text if "://" in text else f"//{text}"
    try:
        parsed = urlparse(candidate)
        host = parsed.hostname
    except Exception:  # noqa: BLE001
        return None
    if not host:
        return None
    return host.strip(".").lower()


def _normalizeHostEntry(entry: str) -> str:
    text = str(entry or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        host = _urlHost(text)
        return (host or "").strip(".")
    if "/" in text:
        text = text.split("/", 1)[0]
    if ":" in text and not text.startswith("["):
        text = text.rsplit(":", 1)[0]
    return text.strip(".")


def _hostAllowed(host: str, entries: Sequence[str]) -> bool:
    for raw in entries:
        allowed = _normalizeHostEntry(raw)
        if not allowed:
            continue
        if host == allowed or host.endswith("." + allowed):
            return True
    return False


def _pointerGeometry(
    toolName: str, params: Dict[str, Any]
) -> Tuple[Optional[List[Tuple[float, float]]], Optional[str]]:
    """取指针动作的点击点/拖拽包围盒；缺坐标返回 (None, reason)。"""
    def _pair(xKey: str, yKey: str) -> Optional[Tuple[float, float]]:
        try:
            return float(params[xKey]), float(params[yKey])
        except (KeyError, TypeError, ValueError):
            return None

    if toolName == "computer_click":
        point = _pair("x", "y")
        return ([point] if point else None), (None if point else "region_unverifiable")
    if toolName == "computer_drag":
        start = _pair("start_x", "start_y")
        end = _pair("end_x", "end_y")
        if not start or not end:
            return None, "region_unverifiable"
        return [start, end], None
    if toolName == "computer_scroll":
        point = _pair("x", "y")
        if point:
            return [point], None
        return None, "region_unverifiable"
    # click_mark / click_text / click_element：无直接几何，策略要求区域屏蔽时 fail-closed
    return None, "region_unverifiable"


def evaluateDesktopPolicy(
    toolName: str,
    params: Optional[Dict[str, Any]],
    *,
    policy: Optional[Dict[str, Any]] = None,
    foregroundTitle: Optional[str] = None,
    expectedVersion: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """评估单工具策略；返回拒绝描述（reason/message/policy_version/details）或 None。"""
    currentPolicy = loadPolicy() if policy is None else policy
    version = policyFingerprint(currentPolicy)
    if expectedVersion is not None and version != str(expectedVersion):
        return {
            "reason": "policy_changed",
            "message": "桌面策略配置已在授权后变化，拒绝执行（须重新授权）",
            "policy_version": version,
            "details": {"expected_version": str(expectedVersion), "current_version": version},
        }
    invalid = _validatePolicy(currentPolicy)
    if invalid:
        return {
            "reason": "invalid_policy",
            "message": f"桌面策略配置非法：{invalid}",
            "policy_version": version,
            "details": {"error": invalid},
        }
    if not currentPolicy:
        return None
    if isBypassTool(toolName):
        return None
    tool = str(toolName or "")
    safeParams = params if isinstance(params, dict) else {}

    def _deny(reason: str, message: str, **details: Any) -> Dict[str, Any]:
        return {
            "reason": reason,
            "message": message,
            "policy_version": version,
            "details": details,
        }

    # 1) 动作黑名单
    actionName, actionClass = describeActionClass(tool)
    blockedActions = {item.strip().lower() for item in _stringList(currentPolicy, "blocked_actions")}
    if blockedActions:
        actionTokens = {actionName.lower(), actionClass.lower(), tool.lower()}
        if actionClass in ("pointer", "typing"):
            actionTokens.add("input")
        if tool.startswith("browser_"):
            actionTokens.add("browser")
        matched = sorted(blockedActions & actionTokens)
        if matched:
            return _deny(
                "action_blocked",
                f"动作 {actionName}（类 {actionClass}）被桌面策略 blocked_actions 禁止",
                action=actionName, action_class=actionClass, matched=matched,
            )

    # 2) 应用身份 + 密码管理器保护
    onlyApps = _stringList(currentPolicy, "only_apps")
    blockedApps = _stringList(currentPolicy, "blocked_apps") + _stringList(
        currentPolicy, "private_apps"
    )
    protection = bool(currentPolicy.get("password_manager_protection"))
    if onlyApps or blockedApps or protection:
        tokens = _resolveAppTokens(tool, safeParams, foregroundTitle)
        if protection:
            for token in tokens:
                lowered = token.lower()
                if any(marker in lowered for marker in _PASSWORD_MANAGER_MARKERS):
                    return _deny(
                        "password_manager_protected",
                        "桌面策略开启密码管理器保护：禁止对密码管理器窗口执行动作",
                        app_tokens=tokens,
                    )
        if blockedApps:
            if not tokens:
                return _deny(
                    "app_unverifiable",
                    "无法确认目标应用身份（缺窗口标题/应用名），blocked_apps 策略按拒绝处理",
                    app_tokens=[],
                )
            for token in tokens:
                for entry in blockedApps:
                    if _matchesAppToken(token, entry):
                        return _deny(
                            "app_blocked",
                            f"目标应用命中 blocked_apps/private_apps 黑名单：{entry}",
                            app_tokens=tokens, matched=entry,
                        )
        if onlyApps:
            if not tokens:
                return _deny(
                    "app_unverifiable",
                    "无法确认目标应用身份（缺窗口标题/应用名），only_apps 策略按拒绝处理",
                    app_tokens=[],
                )
            if not any(
                _matchesAppToken(token, entry)
                for token in tokens
                for entry in onlyApps
            ):
                return _deny(
                    "app_not_allowed",
                    f"目标应用不在 only_apps 白名单内：{tokens[0]}",
                    app_tokens=tokens,
                )

    # 3) 屏蔽区域（指针几何缺失 fail-closed）
    rawRegions = currentPolicy.get("blocked_regions")
    if isinstance(rawRegions, list) and rawRegions:
        regions = [r for r in (_parseRegion(item) for item in rawRegions) if r is not None]
        if tool not in _POINTER_TOOLS:
            pass
        else:
            points, reason = _pointerGeometry(tool, safeParams)
            if points is None:
                return _deny(
                    reason or "region_unverifiable",
                    "屏蔽区域生效但该指针动作无可用几何坐标，按拒绝处理",
                    action=actionName,
                )
            if len(points) == 1:
                px, py = points[0]
                bbox = (px, py, px + 1, py + 1)
                boxes = [bbox]
            else:
                left = min(p[0] for p in points)
                top = min(p[1] for p in points)
                right = max(p[0] for p in points)
                bottom = max(p[1] for p in points)
                boxes = [(left, top, right, bottom)]
            for box in boxes:
                for region in regions:
                    if not (
                        box[2] <= region[0] or box[0] >= region[2]
                        or box[3] <= region[1] or box[1] >= region[3]
                    ):
                        return _deny(
                            "region_blocked",
                            f"指针动作命中被屏蔽区域 {list(region)}",
                            action=actionName, region=list(region),
                        )

    # 4) URL host 白名单（导航类 URL 缺失/非法 fail-closed）
    openHosts = _stringList(currentPolicy, "open_url_hosts")
    if openHosts and tool in _URL_TOOLS:
        rawUrl = safeParams.get("url")
        host = _urlHost(rawUrl)
        if host is None:
            return _deny(
                "url_host_unverifiable",
                "打开 URL 策略生效但目标 URL/host 缺失或非法，按拒绝处理",
                tool=tool,
            )
        if not _hostAllowed(host, openHosts):
            return _deny(
                "url_host_blocked",
                f"目标 URL host 不在 open_url_hosts 白名单内：{host}",
                host=host,
            )

    return None


def preDispatchGate(
    toolName: str,
    params: Optional[Dict[str, Any]],
    *,
    policy: Optional[Dict[str, Any]] = None,
    foregroundTitle: Optional[str] = None,
    tenantId: str = "",
    sessionKey: str = "",
    expectedVersion: Optional[str] = None,
    manager: Any = None,
) -> Optional[Dict[str, Any]]:
    """慢/快步派发前统一复核（策略 → 命中预检 → 受保护输入框）。

    返回 `{"code": "policy_blocked"|"hit_test_failed"|"protected_entry", ...}` 或 None。
    """
    currentPolicy = loadPolicy() if policy is None else policy
    if foregroundTitle is None:
        try:
            from neurova.computer_use import user_activity

            foregroundTitle = user_activity.foregroundWindowTitle()
        except Exception:  # noqa: BLE001 - 前台标题读不到按未知（策略按 fail-closed）
            foregroundTitle = None
    verdict = evaluateDesktopPolicy(
        toolName,
        params,
        policy=currentPolicy,
        foregroundTitle=foregroundTitle,
        expectedVersion=expectedVersion,
    )
    if verdict is not None:
        return {
            "code": "policy_blocked",
            "message": verdict["message"],
            "policy": verdict,
        }
    from neurova.computer_use import hit_test as _hit_test

    hitEnabled = _hit_test.hitTestEnabled(currentPolicy)
    try:
        hitVerdict = _hit_test.preflightPointerAction(
            toolName, params, policy=currentPolicy, manager=manager
        )
    except Exception as exc:  # noqa: BLE001 - 已启用命中预检异常必须 fail-closed
        hitVerdict = (
            {
                "reason": "hit_test_unverifiable",
                "message": f"指针命中预检不可判定（{type(exc).__name__}），按拒绝处理",
                "details": {"error": type(exc).__name__},
            }
            if hitEnabled
            else None
        )
    if hitVerdict is not None:
        return {
            "code": "hit_test_failed",
            "message": hitVerdict["message"],
            "hit_test": hitVerdict,
        }
    from neurova.computer_use import protected_entry

    try:
        protection = protected_entry.checkProtectedEntry(
            toolName, params, tenantId=tenantId, sessionKey=sessionKey
        )
    except Exception as exc:  # noqa: BLE001 - 受保护输入门异常 fail-closed（免误写口令框）
        if str(toolName or "") in protected_entry.PROTECTED_INPUT_TOOLS:
            return {
                "code": "protected_entry",
                "message": f"受保护输入门不可判定（{type(exc).__name__}），按拒绝处理",
                "protected_entry": {"guard_error": type(exc).__name__},
            }
        protection = None
    if protection is not None:
        return {
            "code": "protected_entry",
            "message": protection["message"],
            "protected_entry": protection.get("entry") or {},
        }
    return None


def evaluatePlanPolicy(
    plan: Any,
    *,
    policy: Optional[Dict[str, Any]] = None,
    foregroundTitle: Optional[str] = None,
    expectedVersion: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """对快批计划逐步评估策略（任一步命中即整批拒绝，返回首个拒绝）。"""
    currentPolicy = loadPolicy() if policy is None else policy
    version = policyFingerprint(currentPolicy)
    if expectedVersion is not None and version != str(expectedVersion):
        return evaluateDesktopPolicy(
            "computer_fast", {}, policy=currentPolicy, expectedVersion=expectedVersion
        )
    invalid = _validatePolicy(currentPolicy)
    if invalid:
        return evaluateDesktopPolicy("computer_fast", {}, policy=currentPolicy)
    if not currentPolicy:
        return None
    for step in getattr(plan, "steps", lambda: ())():
        verdict = evaluateDesktopPolicy(
            getattr(step, "tool", ""),
            getattr(step, "params", {}) or {},
            policy=currentPolicy,
            foregroundTitle=foregroundTitle,
        )
        if verdict is not None:
            result = dict(verdict)
            result["details"] = {**(verdict.get("details") or {}), "step_index": getattr(step, "index", None)}
            return result
    return None
