# -*- coding: utf-8 -*-
"""蜂群 SwarmTeamDispatchMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.task_unit import parseTaskUnit
from neurova.agent.swarm_runtime import (
    AUTO_BACKGROUND_ENV,
    _receiptConnection,
    _receiptRejection,
    composeTeamDutyTask,
)

logger = logging.getLogger(__name__)


class SwarmTeamDispatchMixin:
    """SwarmTeamDispatchMixin：状态仅来自 SwarmManager 实例。"""

    async def dispatchTeam(
        self,
        teamId: str,
        task: str,
        taskUnit: Optional[dict] = None,
        session_id: Optional[str] = None,
        initiator_agent: Optional[Any] = None,
        background: bool = True,
        subagentType: str = "general",
        runtimeBudgetSec: Optional[float] = None,
        command_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """把固定团队整体派活（A3 回执幂等包装）。

        ``command_id`` 非空时整段派活走命令回执：同 ID 重试按回执重放结果、
        不重复 spawn；跨会话复用同 ID 报 COMMAND_ID_CONFLICT；曾拒绝的 ID
        不可重试（COMMAND_PREVIOUSLY_REJECTED）。空（缺省）保持原行为。
        """
        cid = str(command_id or "").strip()
        if not cid:
            return await self._dispatchTeamInner(
                teamId, task, taskUnit=taskUnit, session_id=session_id,
                initiator_agent=initiator_agent, background=background,
                subagentType=subagentType, runtimeBudgetSec=runtimeBudgetSec,
            )
        from neurova.core.command_receipt import executeWithReceiptAsync

        async def _afn() -> Dict[str, Any]:
            return await self._dispatchTeamInner(
                teamId, task, taskUnit=taskUnit, session_id=session_id,
                initiator_agent=initiator_agent, background=background,
                subagentType=subagentType, runtimeBudgetSec=runtimeBudgetSec,
            )

        try:
            result, replayed = await executeWithReceiptAsync(
                _receiptConnection(),
                command_id=cid,
                command_type="dispatch_team",
                thread_id=str(session_id or teamId or ""),
                afn=_afn,
            )
        except Exception as exc:  # noqa: BLE001 - 回执三态错误如实转拒绝结构
            return _receiptRejection(exc)
        if replayed:
            result = dict(result or {})
            result["replayed"] = True
        return result

    async def _dispatchTeamInner(
        self,
        teamId: str,
        task: str,
        *,
        taskUnit: Optional[dict] = None,
        session_id: Optional[str] = None,
        initiator_agent: Optional[Any] = None,
        background: bool = True,
        subagentType: str = "general",
        runtimeBudgetSec: Optional[float] = None,
    ) -> Dict[str, Any]:
        """把固定团队整体派活：按名册生成多路 spawn（每成员一路）。

        - 成员职责 prompt 注入任务书角色段（复用 spawn 的 teamMember 注入形态）；
        - taskUnit.dependencies 做**步间编排**：依赖项按名册序号（"0"/"1"…）或
          成员 user_id/显示名声明，派生时映射为该成员的 subagent_id——只允许
          指向名册中更早的成员（后向引用在 spawn 的依赖门处诚实拒绝）；
        - 每一路都走完整 spawn 治理三明治（深度/广度/预算/冷却/并发/错峰照算，
          不绕过）；run 带 teamId 溯源标（origin="team_dispatch"）；
        - 验收门/评审相位/候选制照走（spawn 主链路原样）。
        """
        tid = str(teamId or "").strip()
        if not tid:
            return self._rejection("TEAM_ID_REQUIRED", "dispatch_team 需要 teamId（要派活的固定团队）")
        if not task or not str(task).strip():
            return {"error": "task 不能为空"}
        from neurova.api.endpoints.teams_api import getTeamRoster

        roster = getTeamRoster(tid)
        if roster is None:
            return self._rejection("TEAM_UNKNOWN", f"团队不存在: {tid}")
        members = [m for m in (roster.get("members_detail") or [])
                   if str(m.get("user_id") or "").strip()]
        if not members:
            return self._rejection("TEAM_EMPTY", f"团队 {tid} 名册为空——请先添加团队成员")

        try:
            parsedUnit = parseTaskUnit(taskUnit)
        except ValueError as exc:
            return self._rejection("TASK_UNIT_INVALID", f"task_unit 非法：{exc}")

        # 依赖引用解析表：名册序号 / user_id / 显示名 → 成员位次
        indexByKey: Dict[str, int] = {}
        for idx, member in enumerate(members):
            indexByKey[str(idx)] = idx
            indexByKey.setdefault(str(member.get("user_id") or ""), idx)
            memberName = str(member.get("name") or "")
            if memberName:
                indexByKey.setdefault(memberName, idx)

        dispatches: List[Dict[str, Any]] = []
        spawnedIds: Dict[int, str] = {}
        for idx, member in enumerate(members):
            memberTask = composeTeamDutyTask(str(task), member)
            memberUnit: Optional[Dict[str, Any]] = None
            droppedDeps: List[str] = []
            if parsedUnit is not None:
                unitDict = parsedUnit.toDict()
                remapped: List[str] = []
                for dep in unitDict.get("dependencies") or []:
                    depKey = str(dep or "").strip()
                    targetIdx = indexByKey.get(depKey)
                    if targetIdx is None:
                        # 名册外引用原样保留（外部 subagent_id，交给依赖门判定）
                        remapped.append(depKey)
                    elif targetIdx < idx and targetIdx in spawnedIds:
                        # 名册内更早成员 → 已派生的 subagent_id（依赖门按 run 编排）
                        remapped.append(spawnedIds[targetIdx])
                    else:
                        # 自引用/名册内后向引用：本批派生按名册序进行，该依赖在本批内
                        # 不可满足（等自己/等还没派生的兄弟 = 永久 blocked）——如实丢弃
                        droppedDeps.append(depKey)
                unitDict["dependencies"] = remapped
                memberUnit = unitDict
            result = await self.spawn(
                task=memberTask,
                agent_id=str(member.get("user_id") or "").strip(),
                session_id=session_id,
                background=background,
                origin="team_dispatch",
                stream=True,
                initiator_agent=initiator_agent,
                subagent_type=subagentType,
                task_unit=memberUnit,
                team_id=tid,
                team_role=str(member.get("role") or "") or None,
                teamMemberOverride=dict(member),
                runtimeBudgetSec=runtimeBudgetSec,
            )
            spawnedIds[idx] = str(result.get("subagent_id") or "")
            entry = {
                "member": dict(member),
                "subagent_id": result.get("subagent_id"),
                "status": result.get("status"),
                "rejected": bool(result.get("rejected")),
                "rejection": result.get("rejection"),
                "error": result.get("error"),
            }
            if member.get("executor"):
                # P4-2：外部成员派活回执带画像分（观测，不改变本次派活对象）
                try:
                    from neurova.evolution.harnessn.capability import (
                        get_shared_capability_ledger,
                    )

                    entry["executor_capability"] = get_shared_capability_ledger().score(
                        str(member.get("user_id") or "")
                    )
                except Exception:  # noqa: BLE001 - 画像不可用不阻断派活回执
                    entry["executor_capability"] = None
            if droppedDeps:
                entry["dropped_dependencies"] = droppedDeps
            dispatches.append(entry)
        failed = [d for d in dispatches if d["rejected"] or d.get("error")]
        return {
            "success": True,
            "team_id": tid,
            "team_name": roster.get("name", ""),
            "origin": "team_dispatch",
            "dispatches": dispatches,
            "subagent_ids": [d["subagent_id"] for d in dispatches if d["subagent_id"]],
            "failed_count": len(failed),
            "background": bool(background),
            "hint": "各成员 run 已按名册派生（背景执行用 subagent_status 轮询；"
                    "依赖门按 taskUnit.dependencies 步间编排）" if background else
                    "各成员 run 已按名册派生并等待完成",
            **self._quota_snapshot(),
        }

    def _resolveTeamMember(
        self, teamId: Optional[str], teamRole: Optional[str], task: str,
    ) -> tuple:
        """S9 动态组队：按团队名册选人（不引入角色辩护等重机制）。

        匹配顺序：角色命中（member.role == teamRole，或职责 prompt 含角色值）→
        任务文本点名（成员显示名 / user_id）→ 首个有职责 prompt 的成员 → 首个成员。
        数据单源 = teams_api 的 JSON 落盘（``getTeamRoster`` 只读），不另建团队存储。

        Returns:
            (member dict 或 None, rejection dict 或 None)——rejection 非 None 时
            spawn 直接结构化拒绝（TEAM_UNKNOWN / TEAM_EMPTY / TEAM_ROLE_UNKNOWN）。
        """
        if not teamId:
            return None, None
        from neurova.agent.templates.collaboration_template import AgentRole
        from neurova.api.endpoints.teams_api import getTeamRoster

        roster = getTeamRoster(teamId)
        if roster is None:
            return None, self._rejection("TEAM_UNKNOWN", f"团队不存在: {teamId}")
        members = [m for m in (roster.get("members_detail") or [])
                   if str(m.get("user_id") or "").strip()]
        if not members:
            return None, self._rejection(
                "TEAM_EMPTY", f"团队 {teamId} 名册为空——请先添加团队成员")
        roleValue = str(teamRole or "").strip()
        if roleValue and roleValue not in {r.value for r in AgentRole}:
            return None, self._rejection(
                "TEAM_ROLE_UNKNOWN",
                f"未知团队角色 {roleValue!r}（可选：{', '.join(r.value for r in AgentRole)}）")
        selected: Optional[Dict[str, Any]] = None
        if roleValue:
            matches = [
                m for m in members
                if (str(m.get("role") or "") == roleValue
                    or roleValue in str(m.get("prompt") or ""))
            ]
            selected = self._pickCapabilityWeighted(matches)
        if selected is None:
            matches = [
                m for m in members
                if (
                    (str(m.get("name") or "") and str(m.get("name")) in task)
                    or (
                        str(m.get("user_id") or "")
                        and str(m.get("user_id")) in task
                    )
                )
            ]
            selected = self._pickCapabilityWeighted(matches)
        if selected is None:
            matches = [
                m for m in members if str(m.get("prompt") or "").strip()
            ]
            selected = self._pickCapabilityWeighted(matches)
        return (selected or members[0]), None

    @staticmethod
    def _pickCapabilityWeighted(
        members: List[Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """多候选同分时按执行体能力画像分选人（P4-2；画像只影响选择）。"""
        if not members:
            return None
        if len(members) == 1:
            return members[0]
        try:
            from neurova.evolution.harnessn.capability import (
                get_shared_capability_ledger,
            )

            ledger = get_shared_capability_ledger()
        except Exception:  # noqa: BLE001 - 画像不可用按名册序（首匹配）
            return members[0]
        # max 并列时返回首个匹配，保持名册序确定性。
        return max(
            members,
            key=lambda member: ledger.score(str(member.get("user_id") or "")),
        )

    def _autoBackgroundSeconds(self) -> float:
        """前台自动转后台的窗口（秒）；0/未设 = 关闭（前台等到底）。"""
        raw = (os.environ.get(AUTO_BACKGROUND_ENV) or "").strip()
        try:
            return float(raw) if raw else 0.0
        except ValueError:
            return 0.0
