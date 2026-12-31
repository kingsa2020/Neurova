"""权限模式语义化（P1-4）：plan/build/edit/yolo/guarded（+auto 预留）。

模式语义（落到治理裁决上，只收敛、不放宽 DENY/SANDBOX）：
- PLAN：只读面放行，非只读工具的 ALLOW 收成 ASK（规划态不改世界）；
- BUILD：默认态，治理裁决原样；
- EDIT：工作区文件编辑三工具（file_write/file_create/file_edit）ASK→ALLOW，
  其余（命令/删除）不享受；
- YOLO：ASK→ALLOW（拒绝/沙箱裁决恒不动）；
- GUARDED：裁决不变，但语法级危险门强制生效（设置被关也开）；
- AUTO：预留位，诚实按 BUILD 走（不伪装智能）。

解析优先级：继承上下文（子代理，ContextVar 随派生任务传播）>
治理设置 per-agent 覆写（permission_mode_overrides）> 默认 BUILD。
限制型父模式（plan/guarded）对子代理**只收窄不升级**。
"""

from __future__ import annotations

import contextvars
import os
from contextlib import contextmanager
from typing import Any, Dict, Optional

# 枚举单一事实源已下沉到 security/decision.py；此处 re-export 保持既有导入面。
from neurova.security.decision import PermissionMode
# 纯裁决/上限/继承/旧档映射函数单源在 access_policy（Batch 1 迁移）；此处 re-export 兼容旧导入。
from neurova.security.access_policy import (
    _STRICTNESS,
    FILE_EDIT_TOOLS,
    applyOrgCeiling,
    approvalModeToPermission,
    delegateMode,
    inheritPermissionMode,
    neuacpPermissionToPermission,
)


VALID_MODE_VALUES = frozenset(m.value for m in PermissionMode)
#: 稳定展示/校验顺序（错误提示与 CLI 提示共用，源于枚举成员顺序）
PERMISSION_MODE_VALUES = tuple(m.value for m in PermissionMode)


def normalizeRequestPermissionMode(raw: Any) -> Optional[str]:
    """校验并归一请求级权限模式；None 透传，非法值抛 ValueError（调用方转 422）。"""
    if raw is None:
        return None
    mode = str(raw).strip().lower()
    if mode not in VALID_MODE_VALUES:
        raise ValueError(
            f"permission_mode 非法：{raw}（须为 {'/'.join(PERMISSION_MODE_VALUES)}）"
        )
    return mode

#: 子代理继承的父模式（spawn 时置入，随任务上下文传播到子代理的每次治理预检）
_INHERITED_MODE: contextvars.ContextVar = contextvars.ContextVar(
    "neurova_inherited_permission_mode", default=None
)
#: 当前任务生效模式（治理预检置入，供治理侧读取，如 guarded 语法门强制）
_ACTIVE_MODE: contextvars.ContextVar = contextvars.ContextVar(
    "neurova_active_permission_mode", default=None
)


def _coerceMode(value) -> Optional[PermissionMode]:
    if isinstance(value, PermissionMode):
        return value
    if isinstance(value, str):
        try:
            return PermissionMode(value.strip().lower())
        except ValueError:
            return None
    return None


def resolvePermissionModeFor(agentId, settings=None) -> PermissionMode:
    """agent 级模式解析唯一出处（与 resolveRsiPhaseFor 同形）。

    overrides 命中该 agent（且条目合法）⇒ 覆写值；否则默认 BUILD。
    非法条目不炸装配：该 agent 回落 BUILD。
    """
    from neurova.security.governance_settings import load_governance_settings

    data = settings if settings is not None else load_governance_settings()
    overrides = data.get("permission_mode_overrides")
    if isinstance(overrides, dict):
        mode = _coerceMode(overrides.get(str(agentId or "")))
        if mode is not None:
            return mode
    return PermissionMode.BUILD


_requestMode: contextvars.ContextVar = contextvars.ContextVar(
    "neurova_request_permission_mode", default=None
)


def setRequestPermissionMode(mode: Any) -> None:
    """设置**本轮请求**的权限模式（聊天请求体传入；任务作用域，随请求结束失效）。

    优先级最高：本轮请求 > Agent 配置/治理覆写 > 默认 build。子代理任务
    继承本 ContextVar，并受 inheritPermissionMode 只收窄约束。
    """
    _requestMode.set(_coerceMode(mode))


def clearRequestPermissionMode() -> None:
    _requestMode.set(None)


def resolveEffectivePermissionMode(agent) -> PermissionMode:
    """生效模式解析（优先级从高到低）：

    1. 本轮请求模式（聊天请求体/会话切换传入，ContextVar 随任务传播到子代理）；
    2. 治理设置 per-agent 覆写（permission_mode_overrides）；
    3. 默认 BUILD。

    子代理：继承上下文（父生效模式）对自身模式**只收窄不升级**。
    最终统一套组织天花板（D2 收尾：跨环境请求入口与 MCP 工具/子任务各层
    的共同解析口——请求体传 yolo 也不得越过 NEUROVA_PERMISSION_CEILING；
    天花板未设时行为不变）。
    """
    agentId = str(getattr(getattr(agent, "config", None), "agent_id", "") or "")
    own = resolvePermissionModeFor(agentId)
    requestMode = _coerceMode(_requestMode.get())
    if requestMode is not None:
        own = requestMode
    inherited = _coerceMode(_INHERITED_MODE.get())
    effective = (
        inheritPermissionMode(inherited, own)
        if inherited is not None
        else own
    )
    return applyOrgCeiling(effective, orgCeiling())


@contextmanager
def inheritedModeScope(mode):
    """在作用域内声明「此时派生的子代理继承 mode」；随任务上下文传播。"""
    token = _INHERITED_MODE.set(_coerceMode(mode))
    try:
        yield
    finally:
        _INHERITED_MODE.reset(token)


def setActivePermissionMode(mode):
    """治理预检把本任务生效模式钉进上下文（供治理侧与诊断读取）。"""
    return _ACTIVE_MODE.set(_coerceMode(mode))


def effectiveModeInContext() -> Optional[PermissionMode]:
    return _coerceMode(_ACTIVE_MODE.get()) or _coerceMode(_INHERITED_MODE.get())


def contextForcesGuardedGate() -> bool:
    """当前上下文是否强制开语法级危险门（guarded 模式，设置关也开）。"""
    return effectiveModeInContext() == PermissionMode.GUARDED


# ── D2 权限天花板：组织封顶 + 派活链单入口 + 旧审批档映射 ──

#: 组织天花板注入口（值 = PermissionMode 的 value，如 "guarded"/"plan"）
ORG_CEILING_ENV = "NEUROVA_PERMISSION_CEILING"


def orgCeiling(env: Optional[Dict[str, str]] = None) -> Optional[PermissionMode]:
    """读组织天花板：env 缺省 os.environ。未设/非法值 → None（不封顶）。

    GUARDED/PLAN 这类限制型值作为天花板合法（把全员压严）。
    "auto" 是预留档：按其既定语义（"按 BUILD 走"）落 BUILD 封顶——
    不返回未实现的 AUTO 档，也不因写了 auto 就静默放弃封顶。
    """
    source = os.environ if env is None else env
    mode = _coerceMode(source.get(ORG_CEILING_ENV))
    if mode is None:
        return None
    if mode is PermissionMode.AUTO:
        return PermissionMode.BUILD
    return mode
