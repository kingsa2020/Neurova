# -*- coding: utf-8 -*-
"""权限词汇单一事实源（specs/2026-12-31 §4.4.5，Batch 2）。

并集去重规则：
- 主体保留 `auth/user_group_model.py` 原 `Permission` 全部成员、顺序与值
  （`data/user_groups.json` 序列化零变化）；
- 并入原 `security/rbac.py::Permission` 中不与前者冲突的成员（按 value 去重，
  `USER_READ`/`USER_WRITE`/`USER_DELETE` 三项与主体同名同值，保留主体位置）；
- 退役 `security/rbac.py`：用户组权限检查/序列化只认本模块，不再维护第二份枚举。
"""

from __future__ import annotations

import enum


class Permission(str, enum.Enum):
    """全仓唯一权限枚举（用户组权限 + 行政/系统/审计/技能等管理面权限）。"""

    # ── 用户管理权限（主体） ──
    USER_READ = "user:read"  # 读取用户信息
    USER_WRITE = "user:write"  # 修改用户信息
    USER_DELETE = "user:delete"  # 删除用户
    USER_LIST = "user:list"  # 列出用户

    # ── Agent 管理权限 ──
    AGENT_READ = "agent:read"  # 读取 Agent 信息
    AGENT_WRITE = "agent:write"  # 修改 Agent 配置
    AGENT_DELETE = "agent:delete"  # 删除 Agent
    AGENT_CREATE = "agent:create"  # 创建 Agent
    AGENT_MANAGE = "agent:manage"  # 管理 Agent

    # ── 记忆管理权限 ──
    MEMORY_READ = "memory:read"  # 读取记忆
    MEMORY_WRITE = "memory:write"  # 写入记忆
    MEMORY_DELETE = "memory:delete"  # 删除记忆

    # ── 工具管理权限 ──
    TOOL_READ = "tool:read"  # 读取工具信息
    TOOL_WRITE = "tool:write"  # 修改工具配置
    TOOL_DELETE = "tool:delete"  # 删除工具
    TOOL_CREATE = "tool:create"  # 创建工具

    # ── 系统管理权限 ──
    SYSTEM_ADMIN = "system:admin"  # 系统管理员
    SYSTEM_CONFIG = "system:config"  # 系统配置
    SYSTEM_MONITOR = "system:monitor"  # 系统监控

    # ── 数据分析权限 ──
    ANALYTICS_READ = "analytics:read"  # 读取分析数据
    ANALYTICS_WRITE = "analytics:write"  # 写入分析数据

    # ── 协作权限 ──
    COLLAB_READ = "collaboration:read"  # 读取协作信息
    COLLAB_WRITE = "collaboration:write"  # 修改协作信息
    COLLAB_MANAGE = "collaboration:manage"  # 管理协作

    # ── 并入原 RBAC 词表（不与主体冲突，按 value 去重） ──
    SYSTEM_READ = "system:read"
    SYSTEM_WRITE = "system:write"
    ROLE_READ = "role:read"
    ROLE_WRITE = "role:write"
    ROLE_DELETE = "role:delete"
    API_KEY_READ = "api_key:read"
    API_KEY_WRITE = "api_key:write"
    API_KEY_DELETE = "api_key:delete"
    AUDIT_READ = "audit:read"
    AUDIT_EXPORT = "audit:export"
    CONFIG_READ = "config:read"
    CONFIG_WRITE = "config:write"
    SKILL_READ = "skill:read"
    SKILL_WRITE = "skill:write"
    SKILL_DELETE = "skill:delete"
    WORKFLOW_READ = "workflow:read"
    WORKFLOW_WRITE = "workflow:write"
    WORKFLOW_DELETE = "workflow:delete"
    CHANNEL_READ = "channel:read"
    CHANNEL_WRITE = "channel:write"
    CHANNEL_DELETE = "channel:delete"
    COMPLIANCE_READ = "compliance:read"
    COMPLIANCE_WRITE = "compliance:write"
