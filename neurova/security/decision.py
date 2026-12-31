# -*- coding: utf-8 -*-
"""裁决枚举叶子（单一事实源）：specs/2026-12-31-租户与权限单一执行点设计.md §4.4.5。

本模块**不得 import 任何业务模块**：只定义枚举与协议常量，供 `security/governance.py`、
`security/permission_mode.py`、`security/access_policy.py` 与原调用方共用。
原位置（governance / permission_mode / approval_chain）保留同名 re-export，调用方零改。
"""

from __future__ import annotations

import enum


class GovernanceDecision(str, enum.Enum):
    """统一治理/访问裁决（allow / deny / ask / sandbox）；纯函数与工具治理共用。"""

    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"
    SANDBOX = "sandbox"


class PermissionMode(str, enum.Enum):
    """权限模式（plan/build/edit/yolo/guarded + auto 预留）；语义落裁决在 access_policy。"""

    PLAN = "plan"
    BUILD = "build"
    EDIT = "edit"
    YOLO = "yolo"
    GUARDED = "guarded"
    AUTO = "auto"  # 预留：未实现，按 BUILD 走


#: 审批链协议档位（原 neurova.agent.approval_chain 定义；下沉叶子供纯映射单源使用）
APPROVAL_MODE_INTERACTIVE = "interactive"
APPROVAL_MODE_AUTO_APPROVE = "auto_approve"