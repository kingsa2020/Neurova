# -*- coding: utf-8 -*-
"""蜂群 SwarmDependenciesMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_COMPLETED, SUBAGENT_FAILED, SubAgentRun, requiresReviewConfirmation, transitionRun
from neurova.agent.swarm_runtime import (
    EVENT_ERROR_SUMMARY_CHARS,
    EVENT_TASK_SUMMARY_CHARS,
)

logger = logging.getLogger(__name__)


class SwarmDependenciesMixin:
    """SwarmDependenciesMixin：状态仅来自 SwarmManager 实例。"""

    def _depSatisfied(self, run: SubAgentRun) -> bool:
        """依赖放行判据（η 门）：终态 completed 且验收门未判不达标，且终态可信。

        A1 终态质量分级消费点：weak/none 终态（超时/取消兜底、来路不明）的
        completion 不算合格输入——上层不得把弱终态当强终态消费，须先复核；
        历史空值（直接构造、未经 transitionRun 收口）维持原放行行为（向后兼容）。
        验收灰度关闭时 acceptance 为 None → 退化为"completed 即放行"（判据弱化但门仍在）；
        验收 failed/skipped-judge 的产出不是合格输入（skipped 是诚实降级，仍放行）。
        """
        if run.status != SUBAGENT_COMPLETED:
            return False
        if requiresReviewConfirmation(run):
            return False
        acceptance = run.acceptance or {}
        return acceptance.get("achieved") is not False

    def _settleDependencies(self, run: SubAgentRun) -> None:
        """run 终态结算：判失败依赖未验收的下游；放行依赖已满足的 blocked 任务。"""
        if not self._blocked:
            return
        with self._lock:
            dependents = [bid for bid, info in self._blocked.items()
                          if run.subagent_id in info["deps"]]
            for bid in dependents:
                # 仅在判失败分支出账；放行分支留给 _promoteBlockedIfReady 统一 pop——
                # 否则条目在这里被删、promote 扑空，下游凭空消失（首版实测踩中）
                if not self._depSatisfied(run):
                    info = self._blocked.pop(bid)
                    self._failBlocked(bid, info, run)
        if self._depSatisfied(run):
            self._promoteBlockedIfReady()

    def _cancelBlockedRetry(self, blockedId: str) -> None:
        with self._lock:
            retryHandle = self._blockedRetryHandles.pop(blockedId, None)
        if retryHandle is not None:
            retryHandle.cancel()

    def _scheduleBlockedRetry(
        self, blockedId: str, rejection: Dict[str, Any]
    ) -> None:
        with self._lock:
            if blockedId not in self._blocked or blockedId in self._blockedRetryHandles:
                return
            retryAfterMs = float(rejection.get("retry_after_ms") or 1000)
            retryDelay = max(0.05, retryAfterMs / 1000.0)

            def retryBlocked() -> None:
                self._cancelBlockedRetry(blockedId)
                self._promoteBlockedIfReady()

            self._blockedRetryHandles[blockedId] = asyncio.get_running_loop().call_later(
                retryDelay, retryBlocked
            )

    def _promoteBlockedIfReady(self) -> None:
        """放行依赖已满足的 blocked 任务；资源拒绝时有界延时重试。"""
        with self._lock:
            candidates = [bid for bid, info in self._blocked.items()
                          if all(d in self._runs and self._depSatisfied(self._runs[d])
                                 for d in info["deps"])]
        for bid in candidates:
            with self._lock:
                if self._count_active() >= self.MAX_ACTIVE_CHILDREN:
                    return  # 槽满：留待下一次终态结算再放行
                info = self._blocked.get(bid)
            if info is None:
                continue
            if self._launchRun(info) is None:
                return  # 资源闸拒绝：保留 blocked，由延时重试或后续终态结算复核

    def _launchRun(self, info: Dict[str, Any]) -> Optional[SubAgentRun]:
        """把（blocked 放行的）启动信息落成 SubAgentRun 并异步执行。"""
        # B3：外部成员的适配器在 blocked 登记时已解析（外部 id 不在 Agent
        # 注册表，_resolve_agent 会错拿默认兜底）——放行时原样续用。
        externalAdapter = info.get("external_adapter")
        if externalAdapter is not None:
            agent, resolved_id, _fallback = externalAdapter, str(info["agent_id"]), False
        else:
            agent, resolved_id, _fallback = self._resolve_agent(info["agent_id"])
        model = self._resolve_model_name(agent) if agent is not None else ""
        # D-B：blocked 放行的外部成员同样在落 run 时冻结执行体档案（与主
        # spawn 同口径；登记时的 team_id 已随等待件携带）。
        executorProfile = (
            self._executorProfileFor(str(info["agent_id"]), info.get("team_id"))
            if externalAdapter is not None else None
        )
        run = SubAgentRun(
            subagent_id=info["subagent_id"],
            depth=info["depth"],
            agent_id=resolved_id,
            agent_name=info.get("agent_name") or resolved_id,
            task=info["task"],
            model=model or "",
            origin=info["origin"],
            session_id=info["session_id"],
            member_session_id=f"swarm_{uuid.uuid4().hex[:12]}",
            node_id=info["node_id"],
            execution_id=info["execution_id"],
            subagent_type=info["subagent_type"],
            tool_allowlist=info["tool_allowlist"],
            task_unit=info["task_unit"],
            parent_trace_id=info.get("parent_trace_id") or "",
            data_fence=info.get("data_fence") if (info.get("data_fence") or {}).get("hit_count") else None,
            room_id=info.get("room_id") or "",
            project_id=info.get("project_id") or "",
            team_id=info.get("team_id") or "",
            team_role=info.get("team_role") or "",
            team_member=info.get("team_member"),
            runtime_budget_sec=float(info.get("runtime_budget_sec") or 0.0),
            # D-B：spawn 时刻执行体档案快照（外部成员专有；本仓 agent 为 None/""）
            executor_caps_snapshot=dict(executorProfile["caps"]) if executorProfile else None,
            executor_tool=executorProfile["tool"] if executorProfile else "",
            executor_model=model or "",
            # F5 谱系：blocked 放行时父链取 spawn（登记）时刻的固定值
            tenant_id=self._currentTenantId(),
            parent_subagent_id=info.get("parent_subagent_id") or "",
        )
        with self._lock:
            if self._blocked.get(run.subagent_id) is not info:
                return None
            rejection = self._tryReserveRun(run)
            if rejection is not None:
                logger.info(
                    "Swarm: blocked 放行被资源闸暂缓 id=%s code=%s",
                    run.subagent_id,
                    rejection["rejection"]["code"],
                )
                self._scheduleBlockedRetry(run.subagent_id, rejection)
                return None
            self._cancelBlockedRetry(run.subagent_id)
            self._blocked.pop(run.subagent_id, None)
            self._registerReservedRun(run, externalAdapter)
        self._logRunEvent(run, "spawned", {
            "task": run.task[:EVENT_TASK_SUMMARY_CHARS], "origin": run.origin, "depth": run.depth,
            "subagent_type": run.subagent_type, "model": run.model,
            "parent_trace_id": run.parent_trace_id,
        })
        # B4：blocked 放行的 run 与主 spawn 同点入排队管理面
        self._registerRunQueue(run)
        execTask = asyncio.create_task(
            self._execute(run, agent, info["initiator_agent"], info["stream"])
        )
        execTask.add_done_callback(
            lambda _task, _sid=run.subagent_id: self._forget_task(_sid)
        )
        with self._lock:
            self._tasks[run.subagent_id] = execTask
        return run

    def _failBlocked(self, bid: str, info: Dict[str, Any], upstream: SubAgentRun) -> None:
        """依赖失败/未验收 → 下游不执行、不归档，直接以 failed 终态落账（η 门语义）。"""
        self._cancelBlockedRetry(bid)
        # D-B：依赖门判失败的 run 也落执行体档案快照（外部成员专有）——该 run
        # 终态可续跑，续跑决策需要与 spawn（登记）时刻同口径的快照。
        failedProfile = (
            self._executorProfileFor(str(info.get("agent_id") or ""), info.get("team_id"))
            if info.get("external_adapter") is not None else None
        )
        run = SubAgentRun(
            subagent_id=bid,
            depth=info["depth"],
            agent_id=info["agent_id"],
            agent_name=info.get("agent_name") or info["agent_id"],
            task=info["task"],
            origin=info["origin"],
            session_id=info["session_id"],
            node_id=info["node_id"],
            execution_id=info["execution_id"],
            subagent_type=info["subagent_type"],
            task_unit=info["task_unit"],
            parent_trace_id=info.get("parent_trace_id") or "",
            data_fence=info.get("data_fence") if (info.get("data_fence") or {}).get("hit_count") else None,
            room_id=info.get("room_id") or "",
            project_id=info.get("project_id") or "",
            team_id=info.get("team_id") or "",
            team_role=info.get("team_role") or "",
            team_member=info.get("team_member"),
            # D-B：spawn（登记）时刻执行体档案快照；未执行过，模型名留空
            executor_caps_snapshot=dict(failedProfile["caps"]) if failedProfile else None,
            executor_tool=failedProfile["tool"] if failedProfile else "",
            executor_model="",
            # F5 谱系：同 blocked 登记时刻的固定值
            tenant_id=self._currentTenantId(),
            parent_subagent_id=info.get("parent_subagent_id") or "",
        )
        transitionRun(run, SUBAGENT_FAILED, cause="dependency_failed")
        run.cause = "dependency_failed"
        run.error = (f"dependency_failed（前置 {upstream.subagent_id} 未验收通过："
                     f"{upstream.status}）；本任务未执行，请修复或重派前置后重新派生")
        run.finished_at = time.time()
        with self._lock:
            self._runs[bid] = run
            self._evict_finished_runs()
        self._logRunEvent(run, "spawned", {"task": run.task[:EVENT_TASK_SUMMARY_CHARS],
                                           "origin": run.origin,
                                           "depth": run.depth, "blocked": True})
        self._logRunEvent(run, "terminal", {"status": run.status, "cause": run.cause,
                                            "error": (run.error or "")[:EVENT_ERROR_SUMMARY_CHARS]})
