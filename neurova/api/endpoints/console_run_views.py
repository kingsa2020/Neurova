# -*- coding: utf-8 -*-
"""console 运行/图谱投影辅助（批次 5 拆分：运行视图域从 console.py 迁出）。

四个纯读 helper：parked 行冲突模型名裁剪、图节点成员档案、依赖边 TaskUnit、
审批边记录。路由仍在 console.py / console_runs.py，本模块只承载实现；
console.py 再导出同名符号，`console_api._graph*` 的历史访问与 monkeypatch 缝不破。
"""

from __future__ import annotations

import json
import typing
from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)

def _parkDetailsForRow(row: Dict[str, Any]) -> Dict[str, str]:
    """parked 行 → 冲突双方的模型名（只投这两个键，用户原文仍不外泄）。

    载荷里的 `park_details` 由准入实现写入（`core/agent_run_ledger`）；这里只做
    读取与裁剪，不另造第二份挂起原因。
    """
    if row.get("status") != "parked":
        return {}
    try:
        payload = json.loads(row.get("resume_payload") or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    details = payload.get("park_details") if isinstance(payload, dict) else None
    if not isinstance(details, dict):
        return {}
    return {
        key: str(details.get(key) or "")
        for key in ("pinned_model", "requested_model")
        if str(details.get(key) or "")
    }


def _graphMemberProfiles(rows: typing.List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """图节点成员档案装配（P1-1）：团队名册（用户资产单源）+ 内存 run 态。

    - 团队派活 run：按 team_id 查名册、agent_id=user_id 对位——名册成员带
      ``executor`` 即外部成员（kind=external，executor_tool=目录标识）；
    - 非团队 run：内置注册表解析的 agent（kind=internal），显示名回落 agent_id；
    - 内存 run 在册时补活状态（pending/in_review 等台账看不到的中间态）。
    """
    profiles: Dict[str, Dict[str, Any]] = {}
    rosterCache: Dict[str, Dict[str, Any]] = {}
    memoryRuns: Dict[str, Any] = {}
    try:
        from neurova.agent.swarm import get_swarm_manager

        manager = get_swarm_manager()
        memoryRuns = getattr(manager, "_runs", {}) or {}  # 仅读（与 external_agents_api 同款）
    except Exception:  # noqa: BLE001 - 蜂群管理器不可用时按纯台账投影
        memoryRuns = {}
    for r in rows:
        sid = str(r.get("subagent_id") or "")
        if not sid:
            continue
        agentId = str(r.get("agent_id") or "")
        profile: Dict[str, Any] = {
            "member_name": agentId or sid, "kind": "internal", "executor_tool": "",
        }
        teamId = str(r.get("team_id") or "")
        if teamId:
            roster = rosterCache.get(teamId)
            if roster is None:
                try:
                    from neurova.api.endpoints.teams_api import getTeamRoster

                    roster = getTeamRoster(teamId) or {}
                except Exception:  # noqa: BLE001 - 名册不可用时该 run 按内置成员投影
                    roster = {}
                rosterCache[teamId] = roster
            for member in (roster.get("members_detail") or []):
                if str(member.get("user_id") or "") != agentId:
                    continue
                profile["member_name"] = str(member.get("name") or "") or agentId
                executor = member.get("executor")
                if isinstance(executor, dict) and executor:
                    profile["kind"] = "external"
                    profile["executor_tool"] = str(executor.get("tool")
                                                   or executor.get("kind") or "")
                break
        liveRun = memoryRuns.get(sid)
        liveStatus = str(getattr(liveRun, "status", "") or "") if liveRun is not None else ""
        if liveStatus:
            profile["status"] = liveStatus
        profiles[sid] = profile
    return profiles


def _graphTaskUnits(rows: typing.List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """依赖边数据源：内存 run 态里的 TaskUnit（重启/逐出后缺席=如实缺边，不凭空补）。"""
    taskUnits: Dict[str, Dict[str, Any]] = {}
    try:
        from neurova.agent.swarm import get_swarm_manager

        memoryRuns = getattr(get_swarm_manager(), "_runs", {}) or {}
    except Exception:  # noqa: BLE001
        return taskUnits
    for r in rows:
        sid = str(r.get("subagent_id") or "")
        if not sid:
            continue
        run = memoryRuns.get(sid)
        unit = getattr(run, "task_unit", None) if run is not None else None
        if isinstance(unit, dict) and unit.get("dependencies"):
            taskUnits[sid] = unit
    return taskUnits


def _graphApprovalRecords(subagentIds: typing.List[str]) -> typing.List[Dict[str, Any]]:
    """审批边数据源装配：审批链审计（S8 单源）按 run 配对请求/裁决，再叠
    ApprovalManager 在册待审单（审计写失败 fail-open 的那部分不丢边）。

    返回 {request_id, run_id, level, operation, status(pending|decided),
    decision(approve|reject|''), decided_by, requested_at, decided_at}。
    """
    records: Dict[str, Dict[str, Any]] = {}
    wanted = {str(s or "").strip() for s in subagentIds if str(s or "").strip()}
    try:
        from neurova.security.audit_logger import AuditEventType, get_audit_logger

        audit = get_audit_logger()
        for sid in subagentIds:
            sid = str(sid or "").strip()
            if not sid:
                continue
            try:
                entries = audit.query(event_type=AuditEventType.APPROVAL,
                                      resource_id=sid, limit=50)
            except Exception:  # noqa: BLE001 - 单 run 审计查询失败不阻断其余
                continue
            for entry in sorted(entries, key=lambda e: e.timestamp):
                details = entry.details or {}
                requestId = str(details.get("request_id") or "")
                if not requestId:
                    continue
                rec = records.get(requestId)
                if rec is None:
                    rec = {"request_id": requestId, "run_id": sid, "level": "",
                           "operation": "", "status": "pending", "decision": "",
                           "decided_by": "", "requested_at": 0.0, "decided_at": 0.0}
                    records[requestId] = rec
                phase = str(details.get("phase") or "")
                if phase == "request":
                    rec["level"] = str(details.get("effective_level")
                                       or details.get("level") or "")
                    rec["operation"] = str(details.get("operation") or "")
                    rec["requested_at"] = float(entry.timestamp or 0.0)
                elif phase == "decide":
                    rec["status"] = "decided"
                    rec["decision"] = str(details.get("decision") or "")
                    rec["decided_by"] = str(details.get("decided_by")
                                            or entry.user_id or "")
                    rec["decided_at"] = float(entry.timestamp or 0.0)
    except Exception as exc:  # noqa: BLE001 - 审计面不可用：回落 ApprovalManager 在册单
        logger.debug("审批审计读面不可用，回落 ApprovalManager: %s", exc)
    try:
        from neurova.security.approval_manager import get_approval_manager

        for req in get_approval_manager().get_pending_requests():
            meta = req.metadata or {}
            if meta.get("source") != "swarm":
                continue
            sid = str(meta.get("subagent_id") or "")
            if sid not in wanted:
                continue
            rid = str(req.request_id)
            rec = records.get(rid)
            if rec is None:
                rec = {"request_id": rid, "run_id": sid, "level": "",
                       "operation": "", "status": "pending", "decision": "",
                       "decided_by": "", "requested_at": 0.0, "decided_at": 0.0}
                records[rid] = rec
            rec["level"] = str(meta.get("effective_level")
                               or meta.get("declared_level") or "") or rec["level"]
            rec["operation"] = rec["operation"] or str(req.command or "")[:200]
            try:
                rec["requested_at"] = rec["requested_at"] or req.created_at.timestamp()
            except Exception as exc:  # noqa: BLE001
                logger.debug("审批单入边失败: %s", exc)
    except Exception as exc:  # noqa: BLE001 - 审批管理器不可用：审计面有的照常出边
        logger.debug("审批管理器不可用，审计面有的照常出边: %s", exc)
    return list(records.values())
