# -*- coding: utf-8 -*-
"""项目治理审批、审计与群聊限频状态。"""
import threading
import time
from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "applyProjectGovernanceDecision", "_auditProjectAction",
    "_ledgerProjectEvent", "_registerPendingProjectGovernance",
]


# ════════════════════════════════════════════════════════════════
# S13 项目/群聊 agent 工具面：治理状态与审计/入账单点
# ════════════════════════════════════════════════════════════════

#: 项目治理审批的 pending 快照（request_id → 申请内容）——人批准后由
#: decide_subagent_approval 工具路径经 applyProjectGovernanceDecision 回灌生效
#: （与 teams_api._pendingTeamProposals 同形；房间裁决路径的同步等待由
#: requestRunApproval 的 waiter 预算覆盖）。
_pendingProjectGovernance: Dict[str, Dict[str, Any]] = {}
_pendingProjectGovernanceLock = threading.RLock()
_PENDING_PROJECT_GOVERNANCE_MAX = 200

#: room_post 治理限频的滑动窗口（agent_id → 窗口内发言时间戳）；参数见
#: ToolExecutor.ROOM_POST_RATE_LIMIT_MAX / ROOM_POST_RATE_WINDOW_SECONDS。
_roomPostTimestamps: Dict[str, List[float]] = {}
_roomPostRateLock = threading.RLock()

def _registerPendingProjectGovernance(requestId: str, snapshot: Dict[str, Any]) -> None:
    """登记待批项目治理快照（有界，防无审结的登记表无限增长）。"""
    with _pendingProjectGovernanceLock:
        if requestId not in _pendingProjectGovernance and len(_pendingProjectGovernance) >= _PENDING_PROJECT_GOVERNANCE_MAX:
            oldest = next(iter(_pendingProjectGovernance))
            _pendingProjectGovernance.pop(oldest, None)
        _pendingProjectGovernance[requestId] = snapshot


def applyProjectGovernanceDecision(requestId: str, decidedBy: str = "",
                                   decidedByChannel: str = "") -> Dict[str, Any]:
    """审批批准后回灌项目治理申请（人类成员写入/可见性放宽）。

    与 teams_api.applyTeamProposalDecision 同形：无登记返回 applied=False；
    批准才动项目数据（人批准才生效），并落审计台账（S8 口径：decided_by_channel
    标记裁决通道——decide_subagent_approval 工具路径=parent_agent，房间裁决=room）。
    """
    with _pendingProjectGovernanceLock:
        snapshot = _pendingProjectGovernance.pop(requestId, None)
    if not snapshot:
        return {"applied": False}
    from neurova.collaboration.collaboration_isolation import (
        MemberRole,
        ProjectVisibility,
        get_collaboration_manager,
    )

    iso = get_collaboration_manager()
    project = iso.get_project(str(snapshot.get("project_id") or ""))
    if project is None:
        return {"applied": False, "reason": "project_missing"}
    added: List[str] = []
    for uid in snapshot.get("member_user_ids") or []:
        if uid and not project.is_member(uid):
            project.add_member(uid, MemberRole.VIEWER, invited_by=snapshot.get("agent_id") or None)
            added.append(uid)
    visibilityApplied = ""
    if snapshot.get("visibility") == "team":
        project.visibility = ProjectVisibility.TEAM
        project.updated_at = time.time()
        visibilityApplied = "team"
        # M12：批准共享对象入清单（TEAM 可见性判据，审计可查）
        shared = set(project.metadata.get("teamSharedUserIds") or [])
        shared.update(str(uid) for uid in (snapshot.get("member_user_ids") or []) if uid)
        project.metadata["teamSharedUserIds"] = sorted(shared)
    iso._save_project(project)
    _auditProjectAction("project_governance_applied", project.project_id, {
        "request_id": requestId, "added_members": added,
        "visibility": visibilityApplied, "decided_by": decidedBy,
        "decided_by_channel": str(decidedByChannel or ""),
        "initiator": "agent",
    })
    return {"applied": True, "added_members": added, "visibility": visibilityApplied}


def _auditProjectAction(action: str, projectId: str, details: Dict[str, Any],
                        severity: str = "medium") -> None:
    """S13 项目工具审计单点（强制台账；失败不阻断主流程，日志可见）。"""
    try:
        from neurova.security.audit_logger import (
            AuditEventType,
            AuditLogEntry,
            AuditSeverity,
            get_audit_logger,
        )

        get_audit_logger().log(AuditLogEntry(
            event_type=AuditEventType.TOOL_EXECUTION,
            severity=AuditSeverity(severity),
            user_id=str(details.get("owner_user_id") or details.get("agent_id") or ""),
            action=action,
            resource_type="project",
            resource_id=projectId,
            details=dict(details),
        ))
    except Exception as e:  # noqa: BLE001 - 审计故障不阻断工具主流程
        logger.warning("项目审计落账失败 (%s/%s): %s", action, projectId, e)


def _ledgerProjectEvent(eventName: str, agentId: str, context: Dict[str, Any]) -> None:
    """项目生命周期事件入成本账本（outbox 出口单源；失败不阻断）。"""
    try:
        from neurova.collaboration.cost_ledger_integration import on_collaboration_event

        on_collaboration_event(eventName, [agentId] if agentId else [], context)
    except Exception as e:  # noqa: BLE001 - 入账故障不阻断工具主流程
        logger.warning("项目事件入账失败 (%s): %s", eventName, e)
