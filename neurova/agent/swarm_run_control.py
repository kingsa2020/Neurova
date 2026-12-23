# -*- coding: utf-8 -*-
"""蜂群 SwarmRunControlMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_ACTIVE_STATUSES, SUBAGENT_FAILED, SUBAGENT_FINISHED_STATUSES, SubAgentRun, transitionRun
from neurova.core.agent_run_ledger import SUBAGENT_CAUSE_CANCELLED
from neurova.core.task_tracker import trackBackgroundTask
from neurova.core.tenant_scope import resolve_tenant
from neurova.agent.swarm_runtime import (
    EVENT_ERROR_SUMMARY_CHARS,
    EVENT_TASK_SUMMARY_CHARS,
    _handoffTokenCap,
    _receiptConnection,
    _receiptRejection,
)

logger = logging.getLogger(__name__)


class SwarmRunControlMixin:
    """SwarmRunControlMixin：状态仅来自 SwarmManager 实例。"""

    def cancelRun(self, subagent_id: str, reason: str = "", command_id: Optional[str] = None) -> Dict[str, Any]:
        """父侧叫停一个子代理运行（A3 回执幂等包装）。

        ``command_id`` 非空时走命令回执（同 ID 重试重放结果、不重复执行取消
        副作用）；空（缺省）保持原行为。
        """
        cid = str(command_id or "").strip()
        if not cid:
            return self._cancelRunInner(subagent_id, reason=reason)
        from neurova.core.command_receipt import executeWithReceipt

        try:
            result, replayed = executeWithReceipt(
                _receiptConnection(),
                command_id=cid,
                command_type="cancel_run",
                thread_id=str(subagent_id or ""),
                fn=lambda: self._cancelRunInner(subagent_id, reason=reason),
            )
        except Exception as exc:  # noqa: BLE001 - 回执三态错误如实转拒绝结构
            return _receiptRejection(exc)
        if replayed:
            result = dict(result or {})
            result["replayed"] = True
        return result

    def _cancelRunInner(self, subagent_id: str, reason: str = "") -> Dict[str, Any]:
        """父侧叫停一个子代理运行。

        - 运行中（pending/running/in_review）：取消其 asyncio 任务——CancelledError
          路径的既有收尾（failed/subagent_cancelled 落账、释放槽位、部分报告交接、
          依赖结算）照常生效；
        - blocked 等待件：未启动执行，直接判失败落账（移出等待册，依赖结算不再拉起）；
        - 已终态/未知 id：幂等失败（诚实报错）；
        - 前台运行（父回合内 await，无独立任务句柄）：如实报错不可单独叫停。
        """
        sid = str(subagent_id or "").strip()
        if not sid:
            return {"success": False, "error": "subagent_id 不能为空"}
        with self._lock:
            run = self._runs.get(sid)
            blocked = self._blocked.pop(sid, None) if run is None else None
        if run is None and blocked is None:
            return {"success": False, "error": f"未找到子 Agent 运行记录: {sid}"}
        if run is None:
            self._cancelBlockedRetry(sid)
            # D-B：blocked 等待件被叫停也落执行体档案快照（外部成员专有）——
            # 该 run 落终态后仍可续跑，续跑决策需要与登记时刻同口径的快照。
            blockedProfile = (
                self._executorProfileFor(str(blocked.get("agent_id") or ""),
                                         blocked.get("team_id"))
                if blocked.get("external_adapter") is not None else None
            )
            failed = SubAgentRun(
                subagent_id=sid, depth=blocked.get("depth", 1),
                agent_id=blocked.get("agent_id", ""),
                agent_name=blocked.get("agent_name") or blocked.get("agent_id", ""),
                task=blocked.get("task", ""),
                origin=blocked.get("origin", "chat"),
                session_id=blocked.get("session_id"),
                node_id=blocked.get("node_id"),
                execution_id=blocked.get("execution_id"),
                subagent_type=blocked.get("subagent_type", "general"),
                task_unit=blocked.get("task_unit"),
                parent_trace_id=blocked.get("parent_trace_id", ""),
                team_id=str(blocked.get("team_id") or ""),
                # D-B：spawn（登记）时刻执行体档案快照；未执行过，模型名留空
                executor_caps_snapshot=dict(blockedProfile["caps"]) if blockedProfile else None,
                executor_tool=blockedProfile["tool"] if blockedProfile else "",
                executor_model="",
                # F5 谱系：同 blocked 登记时刻的固定值
                tenant_id=self._currentTenantId(),
                parent_subagent_id=blocked.get("parent_subagent_id", ""),
            )
            transitionRun(failed, SUBAGENT_FAILED, cause=SUBAGENT_CAUSE_CANCELLED)
            failed.cause = SUBAGENT_CAUSE_CANCELLED
            failed.error = "subagent_cancelled（依赖等待中被叫停，未启动执行）"
            failed.finished_at = time.time()
            with self._lock:
                self._runs[sid] = failed
                self._evict_finished_runs()
            self._logRunEvent(failed, "cancelled", {
                "reason": str(reason or "")[:160], "phase": "blocked"})
            return {"success": True, "subagent_id": sid, "status": failed.status,
                    "cancelled": True, "note": "等待依赖中被叫停，未启动执行"}
        if run.status in SUBAGENT_FINISHED_STATUSES:
            return {"success": False,
                    "error": f"子代理已终态（{run.status}），无需叫停"}
        with self._lock:
            task = self._tasks.get(sid)
        if task is None:
            return {"success": False,
                    "error": "该子任务随父回合前台阻塞运行，无独立任务句柄可叫停"
                             "（如需可停，请以 background=true 派生）"}
        run.cancel_note = str(reason or "").strip() or "父代理主动叫停"

        # 取消落账兜底：若 cancel 早于成员任务的首个执行步，协程体从未运行，
        # CancelledError 处理器不会执行——这里在任务收尾时把 run 如实判为
        # cancelled 终态（幂等：协程处理器已落账则跳过）。
        def _finalizeCancelled(_task) -> None:
            if run.status in SUBAGENT_ACTIVE_STATUSES:
                transitionRun(run, SUBAGENT_FAILED, cause=SUBAGENT_CAUSE_CANCELLED)
                run.cause = SUBAGENT_CAUSE_CANCELLED
                run.error = f"subagent_cancelled（{run.cancel_note}；任务未产出）"
                run.finished_at = time.time()
                with self._lock:
                    self._evict_finished_runs()
                self._release_slot(run)
                self._logRunEvent(run, "terminal", {
                    "status": run.status, "cause": run.cause,
                    "error": run.error[:EVENT_ERROR_SUMMARY_CHARS]})
                self._settleDependencies(run)

        # 跨线程投递必须走 call_soon_threadsafe：cancelRun 可能在无事件循环的
        # 线程被调（工具/API 线程），task.cancel()/add_done_callback() 内部的
        # call_soon 不唤醒 spawnLoop——若外部传导（run_coroutine_threadsafe）
        # 先唤醒循环并抢先收尾任务，随后的回调登记将无人唤醒，兜底落账
        # _finalizeCancelled 迟迟不执行（实测 status 停在 pending）。先挂
        # 回调再发取消，保证终态落账必达。
        taskLoop = task.get_loop()
        taskLoop.call_soon_threadsafe(task.add_done_callback, _finalizeCancelled)
        taskLoop.call_soon_threadsafe(task.cancel)
        # B3：外部成员把叫停同步传导进外部代理进程（task.cancel 只取消本仓侧
        # 的等待协程，外部子进程仍在跑——必须经 adapter.cancel 发 session/cancel）。
        self._cancelExternalMember(sid)
        self._logRunEvent(run, "cancelled", {"reason": run.cancel_note})
        return {"success": True, "subagent_id": sid, "status": "cancelling",
                "hint": "取消已发出；终态将以 failed(subagent_cancelled) 落账，"
                        "subagent_status 可确认"}

    def _cancelExternalMember(self, sid: str) -> None:
        """B3：向外部编码代理成员传导叫停（cancelRun → adapter.cancel →
        executor.cancel → ACP session/cancel）。

        best-effort：叫停主信号是 ``task.cancel()``（本仓侧等待协程照常取消
        收账）；这里负责让外部子进程也停下来。cancelRun 可能在无事件循环的
        线程被调（工具/API 线程）——协程经 spawn 时登记的循环投递；投递失败
        （循环已关等）记 debug，不影响取消主流程。
        """
        with self._lock:
            registered = self._externalAdapters.get(sid)
        if registered is None:
            return
        adapter, spawnLoop = registered
        try:
            runningLoop = asyncio.get_running_loop()
        except RuntimeError:
            runningLoop = None
        try:
            if runningLoop is not None:
                trackBackgroundTask(runningLoop.create_task(adapter.cancel()))
            else:
                asyncio.run_coroutine_threadsafe(adapter.cancel(), spawnLoop)
            logger.info("Swarm: 外部成员叫停已传导 (subagent_id=%s)", sid)
        except Exception as e:  # noqa: BLE001 - 传导失败不阻断取消主流程
            logger.debug("Swarm: 外部成员叫停传导失败 (subagent_id=%s): %s", sid, e)

    def rollbackSubagent(self, subagent_id: str,
                         command_id: Optional[str] = None) -> Dict[str, Any]:
        """C2 接线（G3 收敛面）：把子代理 member 会话回滚到最近检查点。

        机制全在 ``NeuacpMemberSurface.rollback``（CheckpointService 事务化
        恢复：恢复前自动留 pre-restore 快照、apply 失败自动回滚；能力闸
        conversation_rollback 在面内 fail-closed）。本方法只做 run 解析、
        能力未声明的转译（CapabilityNotDeclared → 结构化拒绝）与事件留痕。
        ``command_id`` 非空时走命令回执（同 ID 重试重放结果，不重复执行）。
        """
        cid = str(command_id or "").strip()
        if not cid:
            return self._rollbackSubagentInner(subagent_id)
        from neurova.core.command_receipt import executeWithReceipt

        try:
            result, replayed = executeWithReceipt(
                _receiptConnection(),
                command_id=cid,
                command_type="rollback_subagent",
                thread_id=str(subagent_id or ""),
                fn=lambda: self._rollbackSubagentInner(subagent_id),
            )
        except Exception as exc:  # noqa: BLE001 - 回执三态错误如实转拒绝结构
            return _receiptRejection(exc)
        if replayed:
            result = dict(result or {})
            result["replayed"] = True
        return result

    def _rollbackSubagentInner(self, subagent_id: str) -> Dict[str, Any]:
        """rollbackSubagent 的无回执内层（同一命令的组成部分，不单独进回执）。"""
        sid = str(subagent_id or "").strip()
        if not sid:
            return {"success": False, "error": "subagent_id 不能为空"}
        with self._lock:
            run = self._runs.get(sid)
        if run is None:
            return {"success": False, "error": f"未找到子 Agent 运行记录: {sid}"}
        from neurova.agent.neuacp.adapter_surface import (
            CapabilityNotDeclared,
            NeuacpMemberSurface,
        )

        try:
            result = NeuacpMemberSurface.forRun(run).rollback()
        except CapabilityNotDeclared as exc:
            self._logRunEvent(run, "rollback_rejected", {
                "reason": str(exc)[:EVENT_ERROR_SUMMARY_CHARS]})
            return {"success": False, "error": str(exc)}
        self._logRunEvent(run, "rollback", {
            "success": bool((result or {}).get("success")),
            "restored_ref": str((result or {}).get("restored_ref") or ""),
            "pre_restore_ref": str((result or {}).get("pre_restore_ref") or ""),
        })
        return result

    async def updateSubagent(
        self,
        subagentId: str,
        message: str,
        mode: str = "steer",
        background: bool = False,
        session_id: Optional[str] = None,
        initiator_agent: Optional[Any] = None,
        command_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """改需求（A3 回执幂等包装）。

        ``command_id`` 非空时整段改需求走命令回执（同 ID 重试重放、不重复
        注入/重派）；空（缺省）保持原行为。restart 内部的二次续跑调用走
        inner，不再进回执（同一命令的组成部分，不是新命令）。
        """
        cid = str(command_id or "").strip()
        if not cid:
            return await self._updateSubagentInner(
                subagentId, message, mode=mode, background=background,
                session_id=session_id, initiator_agent=initiator_agent,
            )
        from neurova.core.command_receipt import executeWithReceiptAsync

        async def _afn() -> Dict[str, Any]:
            return await self._updateSubagentInner(
                subagentId, message, mode=mode, background=background,
                session_id=session_id, initiator_agent=initiator_agent,
            )

        try:
            result, replayed = await executeWithReceiptAsync(
                _receiptConnection(),
                command_id=cid,
                command_type="update_subagent",
                thread_id=str(session_id or subagentId or ""),
                afn=_afn,
            )
        except Exception as exc:  # noqa: BLE001 - 回执三态错误如实转拒绝结构
            return _receiptRejection(exc)
        if replayed:
            result = dict(result or {})
            result["replayed"] = True
        return result

    async def _updateSubagentInner(
        self,
        subagentId: str,
        message: str,
        *,
        mode: str = "steer",
        background: bool = False,
        session_id: Optional[str] = None,
        initiator_agent: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """改需求（interrupt|enqueue 双策略，对照批）。

        - 终态 run → 走既有续跑链（resumeFinishedRun：member 会话复用 + 溯源）；
        - 运行中 run：
          mode=steer（默认，尽力而为）→ 新指令注入成员会话插话队列，成员下一
            工具轮可见；若成员已不再调用工具则不会送达（如实提示，可改 restart）；
          mode=restart → 先叫停再按终态续跑链重派（resumed_from 溯源保留）。
        - C2 接线（G3 收敛面）：mode=fork → 经 NeuacpMemberSurface.fork 派生
            新分支 run（新 member 会话、resumed_from 溯源），原 run 不叫停不改动；
          mode=resume → 显式点名续跑（只针对终态 run，语义同缺省续跑链）。
        """
        sid = str(subagentId or "").strip()
        text = str(message or "").strip()
        if not sid:
            return {"success": False, "error": "subagent_id 不能为空"}
        if not text:
            return {"success": False, "error": "message 不能为空（新需求/修正指令）"}
        with self._lock:
            run = self._runs.get(sid)
        if run is None:
            return {"success": False, "error": f"未找到子 Agent 运行记录: {sid}"}
        # C2 接线：mode 字典扩容（steer/restart 既有 + resume/fork 新增）。
        # 未知 mode 结构化拒绝（不静默当 steer——那会把语义错误的调用悄悄放行）。
        if mode not in ("steer", "restart", "resume", "fork"):
            return {"success": False,
                    "error": f"mode 仅支持 steer/restart/resume/fork（收到: {mode}）"}
        if mode == "fork":
            # fork：经收敛面派生新分支 run（原 run 不叫停不改动，进行中任务
            # 不受影响）。能力闸在面内：外部成员未声明 fork →
            # CapabilityNotDeclared（诚实拒绝）；内部 agent（caps None）放行。
            from neurova.agent.neuacp.adapter_surface import (
                CapabilityNotDeclared,
                NeuacpMemberSurface,
            )

            # B2 多触发点：fork 派生前把原 run 的任务书+产出经上下文传递工件
            # 随分支任务投递（同续跑形态：登记/预算/inline 投递/事件留痕，
            # transfer type 用 fork 语义）。工件需要原 run 已终态的产出
            # （report）——运行中来源无产出可交接，fork 照常不带工件（不假装
            # 带了，与 surface.fork「不叫停不改动」既有约束一致）。工件构建
            # 失败诚实降级不阻断 fork：分支从新会话起步，缺工件如实留痕
            # （context_transfer_failed），不静默截断也不编造。
            forkTask = text
            if run.status in SUBAGENT_FINISHED_STATUSES:
                handoffText, handoffMeta = self._buildResumeHandoff(
                    run, transfer_type="fork", intro_label="分支衔接")
                if handoffText:
                    forkTask = f"{handoffText}\n\n[分支任务]\n{text}"
                # handoffMeta.get("failed") 时不阻断：fork 照常派生（失败原因
                # 已由 _buildResumeHandoff 落 context_transfer_failed 事件）。
            try:
                forkResult = await NeuacpMemberSurface.forRun(run).fork(
                    forkTask, background=background)
            except CapabilityNotDeclared as exc:
                self._logRunEvent(run, "fork_rejected", {
                    "reason": str(exc)[:EVENT_ERROR_SUMMARY_CHARS]})
                return {"success": False, "error": str(exc)}
            self._logRunEvent(run, "forked", {
                "branch_subagent_id": str((forkResult or {}).get("subagent_id") or ""),
                "message": text[:EVENT_TASK_SUMMARY_CHARS],
            })
            if (isinstance(forkResult, dict) and not forkResult.get("error")
                    and not forkResult.get("rejected")):
                forkResult = dict(forkResult)
                forkResult["forked_from"] = run.subagent_id
            return forkResult
        if mode == "resume" and run.status in SUBAGENT_ACTIVE_STATUSES:
            return {"success": False,
                    "error": f"子代理 {sid} 仍在运行（status={run.status}）——"
                             "mode=resume 只针对已终态的运行；运行中改需求请用 "
                             "mode=steer（注入会话）或 mode=restart（先叫停再重派）"}
        if run.status in SUBAGENT_ACTIVE_STATUSES:
            if mode == "restart":
                cancelResult = self._cancelRunInner(sid, reason="改需求重派（先叫停再重派）")
                if not cancelResult.get("success"):
                    return {"success": False,
                            "error": f"叫停失败：{cancelResult.get('error', '')}"}
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    with self._lock:
                        cur = self._runs.get(sid)
                    if cur is None or cur.status in SUBAGENT_FINISHED_STATUSES:
                        break
                    await asyncio.sleep(0.02)
                return await self._updateSubagentInner(
                    sid, message, mode="steer", background=background,
                    session_id=session_id, initiator_agent=initiator_agent)
            # G3 收敛面：steer 经 NeuacpMemberSurface（邮箱机制不依赖 agent 侧
            # 支持，面内不加能力闸；编排层禁止绕过面直写队列）。
            from neurova.agent.neuacp.adapter_surface import NeuacpMemberSurface

            delivered = NeuacpMemberSurface.forRun(run).steer(text)
            self._logRunEvent(run, "update_injected", {
                "mode": "steer", "delivered": bool(delivered), "message": text[:120],
            })
            if not delivered:
                return {"success": False,
                        "error": "插话队列已满，注入失败（可稍后重试或改用 mode=restart）"}
            return {"success": True, "subagent_id": sid, "delivered": "steer",
                    "hint": "新指令将在成员下一工具轮生效；若成员已不再调用工具，"
                            "本条不会送达——可用 mode=restart 先叫停再重派"}
        return await self.resumeFinishedRun(
            sid, message, session_id=session_id,
            initiator_agent=initiator_agent, background=background,
        )

    async def resumeFinishedRun(
        self,
        subagentId: str,
        message: str,
        session_id: Optional[str] = None,
        initiator_agent: Optional[Any] = None,
        background: bool = False,
    ) -> Dict[str, Any]:
        """续跑一条已终态（completed/failed）的子 Agent（工具清单 3.1-3 续）。

        终态子 Agent 复活语义：member 会话键按决策复用——子 Agent 上一段的
        对话历史由既有会话恢复机制带回，续跑不是从零重派；上一段的 report
        （失败时为部分交接件）附在续跑任务里作衔接上下文。治理闸（深度/广度/
        预算/冷却/并发/错峰）与全新派生走同一条 spawn 路径。

        D-B（provider 中途切换放开·按租户隔离）：
        - 租户红线先于一切：非 admin 跨租户（run 谱系租户 / 团队租户不匹配）
          与「未找到」同形拒绝（不泄露存在性）；admin 豁免但落审计事件；
        - 续跑方式由「spawn 时刻执行体快照 vs 名册现值」经
          decideProviderTransition 五结果决策：reuse / switch_model_in_session
          （复用 member 会话）、restart_and_resume / create_with_handoff
          （重开 member 会话、交接工件随行）、reject（诚实拒绝带指引）；
        - 快照缺失的存量 run 按同 executor 同模型处理（向后兼容）。
        """
        if not (subagentId or "").strip():
            return {"error": "subagent_id 不能为空"}
        if not (message or "").strip():
            return {"error": "message 不能为空——请带续跑指令"}
        with self._lock:
            old = self._runs.get(subagentId)
        if old is None:
            return {"error": f"未找到子 Agent 运行记录: {subagentId}"}
        # ── D-B 租户隔离红线（§6.4；先于终态判定——跨租户连状态都不许探）──
        # 目标租户 = run 谱系租户 + 目标 agent 配置租户（外部成员=团队租户）。
        # 非 admin 跨租户一律拒绝，应答与「未找到」同形（teams_api 404 同纪律，
        # 不泄露目标存在性）；admin 豁免但落审计事件（resume_cross_tenant_admin）。
        from neurova.core.identity_context import get_request_user_id

        initiatorTenant = self._currentTenantId()
        targetTenant = resolve_tenant(old)
        teamTenant = self._teamTenantId(old.team_id)
        crossTenant = (
            targetTenant != initiatorTenant
            or (teamTenant is not None and teamTenant != initiatorTenant)
        )
        if crossTenant:
            if self._initiatorIsPlatformAdmin():
                self._logRunEvent(old, "resume_cross_tenant_admin", {
                    "initiator": str(get_request_user_id() or ""),
                    "initiator_tenant": initiatorTenant,
                    "target_tenant": targetTenant,
                    "team_tenant": teamTenant,
                })
                logger.warning(
                    "Swarm: admin 跨租户续跑豁免 run=%s initiator=%s@%s "
                    "target_tenant=%s team_tenant=%s",
                    old.subagent_id, get_request_user_id(), initiatorTenant,
                    targetTenant, teamTenant,
                )
            else:
                logger.warning(
                    "Swarm: 跨租户续跑被拒（§6.4）run=%s initiator=%s@%s "
                    "target_tenant=%s team_tenant=%s",
                    old.subagent_id, get_request_user_id(), initiatorTenant,
                    targetTenant, teamTenant,
                )
                return {"error": f"未找到子 Agent 运行记录: {subagentId}"}
        if old.status not in SUBAGENT_FINISHED_STATUSES:
            return {
                "error": f"子 Agent {subagentId} 仍在运行（status={old.status}）——"
                         "续跑只针对已终态的运行；进行中的请用 subagent_status 等待",
            }
        # ── D-B 五结果决策：spawn 时刻执行体快照 vs 名册现值 ─────────────
        # 快照在（新外部成员 run）：tool/model 现值比对得 same_executor /
        # model_changed，installed 取 which 浅探测，走 decideProviderTransition。
        # 快照缺（存量 run / 本仓 agent）：按同 executor 同模型处理（向后兼容，
        # C5 原判定——能力档既无 session_reuse 也无 resume 时诚实拒绝）。
        snapshotCaps = getattr(old, "executor_caps_snapshot", None)
        sameExecutor, modelChanged, targetInstalled = True, False, True
        currentTool, currentModel = "", ""
        decision = None
        # C2 接线（G3 收敛面）：会话内换模型分支经 surface.switchModel 判定，
        # 面内拒绝（能力未声明/决策 reject）时携带的诚实原因。
        switchError = ""
        if isinstance(snapshotCaps, dict) and snapshotCaps:
            current = self._resumeTargetProfile(old)
            if current is None:
                return {
                    "success": False,
                    "error": "续跑目标执行体档案已不可得（名册成员或 executor 已"
                             "移除/禁用）——请重派全新任务或恢复其 executor 配置",
                }
            currentTool = str(current.get("tool") or "")
            currentModel = str(current.get("model") or "")
            sameExecutor = currentTool == str(getattr(old, "executor_tool", "") or "")
            modelChanged = currentModel != str(getattr(old, "executor_model", "") or "")
            targetInstalled = bool(current.get("installed"))
            if sameExecutor and modelChanged:
                # C2 接线：切换分支改经 surface.switchModel 做能力闸 + 五结果
                # 决策（编排层禁止绕过面自判；外部成员未声明
                # model_switch_in_session → 面内 CapabilityNotDeclared，转既有
                # 结构化拒绝；决策语义与 decideProviderTransition 同一口径）。
                from neurova.agent.neuacp.adapter_surface import (
                    CapabilityNotDeclared,
                    NeuacpMemberSurface,
                )

                try:
                    switchVerdict = NeuacpMemberSurface.forRun(old).switchModel(
                        currentModel)
                except CapabilityNotDeclared as exc:
                    decision, switchError = "reject", str(exc)
                else:
                    decision = switchVerdict.get("decision") or "reject"
                    if not switchVerdict.get("success"):
                        switchError = str(switchVerdict.get("error") or "")
            else:
                from neurova.agent.neuacp.catalog import decideProviderTransition

                decision = decideProviderTransition(
                    snapshotCaps, current.get("caps") or {},
                    same_executor=sameExecutor, target_installed=targetInstalled,
                    model_changed=modelChanged,
                )
        else:
            memberCaps = self._memberExecutorCaps(old)
            if memberCaps is not None:
                from neurova.agent.neuacp.catalog import decideProviderTransition

                decision = decideProviderTransition(
                    memberCaps, memberCaps,
                    same_executor=True, target_installed=True, model_changed=False,
                )
        # 决策事件（D-B 增补 same_executor/model_changed/tenant_checked 键；
        # decision 键维持原名，向后兼容）
        self._logRunEvent(old, "resume_decision", {
            "decision": decision,
            "same_executor": sameExecutor,
            "model_changed": modelChanged,
            "tenant_checked": True,
        })
        if switchError:
            # C2：面内拒绝（能力未声明/请求模型不一致/目标不可用）——诚实原因
            # 已由收敛面给出，这里原样透出（不另造第二份拒绝文案）。
            return {"success": False, "error": switchError}
        if decision == "reject":
            return {
                "success": False,
                "error": self._resumeRejectReason(
                    old, sameExecutor=sameExecutor, modelChanged=modelChanged,
                    targetInstalled=targetInstalled, currentTool=currentTool,
                    currentModel=currentModel),
            }

        # B2（参照系 ac 借鉴）：续跑衔接升级为上下文传递工件（登记/预算/省略
        # 可恢复/inline 投递/事件留痕），替代旧的 report[:4000] 裸截断。
        task = message.strip()
        # G3 收敛面：交接工件构建经 NeuacpMemberSurface（跨 executor 时在面内
        # 按既有五结果判定同口径要求 handoff_inject；工件本体仍复用
        # _buildResumeHandoff 单一实现，编排层禁止绕过面直建）。
        from neurova.agent.neuacp.adapter_surface import NeuacpMemberSurface

        handoffText, handoffMeta = NeuacpMemberSurface.forRun(old).handoffArtifact(message)
        if handoffText:
            task = f"{handoffText}\n\n[续跑指令]\n{task}"
        elif handoffMeta.get("failed"):
            # 诚实降级：交接工件构建失败（如预算不足）不静默截断——旧产出仍可
            # 经 member 会话恢复机制带回，但本次续跑如实标注未带衔接工件。
            return {
                "success": False,
                "error": f"上下文交接工件构建失败：{handoffMeta.get('reason', '')}"
                         "（可调大 NEUROVA_CONTEXT_HANDOFF_TOKEN_CAP 后重试；"
                         "旧产出仍可经成员会话历史 recall）",
            }
        # D-B 落地：reuse / switch_model_in_session 复用 member 会话（历史由
        # 既有会话恢复带回；后者换模型发生在同一会话内）；restart_and_resume /
        # create_with_handoff 重开 member 会话（旧产出经上方交接工件随行，
        # resumed_from 溯源保留）；decision None（本仓 agent / 无名册）维持原样复用。
        reuseSession = decision is None or decision in ("reuse", "switch_model_in_session")
        # 团队谱系随行：team_id 原样回传并显式点名原成员（不重走自动选人——
        # 旧「team_id 不随行」的顾虑由点名化解；外部成员由此解析到名册现值
        # 执行体，正是 D-B 中途切换的落点）。
        teamOverride = None
        if old.team_id:
            teamOverride = (dict(old.team_member) if old.team_member
                            else self._rosterMemberOverride(old.team_id, old.agent_id))
        result = await self.spawn(
            task,
            agent_id=old.agent_id,
            session_id=session_id if session_id is not None else old.session_id,
            background=background,
            origin="chat",
            stream=True,
            initiator_agent=initiator_agent,
            subagent_type=old.subagent_type,
            reuse_member_session_id=old.member_session_id if reuseSession else None,
            resumed_from=old.subagent_id,
            # S12：续跑是同一条协作的延续，project/room 归属标随行（档案才不断链）；
            # team_id 随行 + 点名原成员（D-B：外部成员续跑须重解析名册现值执行体）。
            room_id=old.room_id or None,
            project_id=old.project_id or None,
            team_id=old.team_id or None,
            team_role=old.team_role or None,
            teamMemberOverride=teamOverride,
        )
        if isinstance(result, dict) and not result.get("error") and not result.get("rejected"):
            result["provider_transition"] = decision
        return result

    def _memberExecutorCaps(self, run: SubAgentRun) -> Optional[Dict[str, Any]]:
        """外部成员的执行体能力档（C5 消费点）；本仓 agent / 无名册 → None。

        能力档只来自 neuacp 目录声明（单一事实源）：按 run.team_id 查名册、
        按 agent_id 对位成员，取其 executor.tool 的目录声明。查询失败一律
        None（不设限，不因名册读故障阻断续跑）。
        """
        profile = self._executorProfileFor(run.agent_id, run.team_id)
        return profile["caps"] if profile else None

    def _executorProfileFor(self, agentId: Optional[str],
                            teamId: Optional[str]) -> Optional[Dict[str, Any]]:
        """外部成员执行体档案单源（D-B）：{"tool", "caps"}；不可得 → None。

        能力档只来自 neuacp 目录声明（单一事实源）：按 team_id 查名册、按
        agent_id 对位成员，取其 executor.tool 与目录能力档出口拷贝。查询失败
        一律 None——调用方按各自语义处置（spawn 不落快照、续跑 fail-closed）。
        """
        try:
            if not agentId or not teamId:
                return None
            from neurova.agent.neuacp.catalog import capabilitiesFor
            from neurova.api.endpoints.teams_api import getTeamRoster

            roster = getTeamRoster(str(teamId))
            for member in (roster or {}).get("members_detail") or []:
                if str(member.get("user_id") or "") != str(agentId):
                    continue
                spec = member.get("executor")
                if not isinstance(spec, dict) or not str(spec.get("tool") or "").strip():
                    return None
                tool = str(spec.get("tool"))
                return {"tool": tool, "caps": capabilitiesFor(tool)}
        except Exception as exc:  # noqa: BLE001 - 名册/目录读故障不阻断主链
            logger.debug("成员执行体档案读取失败: %s", exc)
            return None
        return None

    def _resumeTargetProfile(self, run: SubAgentRun) -> Optional[Dict[str, Any]]:
        """续跑时刻的目标执行体档案（D-B）：{tool, caps, model, installed}。

        与 spawn 时刻快照（executor_caps_snapshot/executor_tool/executor_model）
        同口径：tool/caps 取名册现值（_executorProfileFor 单源），model 经既有
        解析链从当前执行体适配器读数，installed 取 which 浅探测。名册不可得
        → None（调用方 fail-closed 拒绝，不猜）。
        """
        profile = self._executorProfileFor(run.agent_id, run.team_id)
        if profile is None:
            return None
        tool = profile["tool"]
        try:
            from neurova.agent.neuacp.catalog import probeToolHealth

            installed = bool(probeToolHealth(tool, deep=False).get("installed"))
        except Exception:  # noqa: BLE001 - 探测故障按未安装处理（fail-closed）
            installed = False
        model = ""
        try:
            adapter, _error = self._resolveExternalMember(run.agent_id, run.team_id)
            if adapter is not None:
                model = self._resolve_model_name(adapter) or ""
        except Exception as exc:  # noqa: BLE001 - 模型读数失败按空串比较（不阻断决策）
            logger.debug("续跑目标模型名读取失败（按空串比较）: %s", exc)
        return {"tool": tool, "caps": profile["caps"], "model": model,
                "installed": installed}

    def _rosterMemberOverride(self, teamId: str, agentId: str) -> Optional[Dict[str, Any]]:
        """从名册现值构造 teamMemberOverride（续跑点名原成员，不重走自动选人）。

        旧续跑「team_id 不随行」是怕重走选人改变续跑语义；显式点名同名成员后
        team_id 可安全随行——外部成员由此重新解析到名册现值执行体（D-B 中途
        切换的落点）。成员已不在名册 → None（spawn 侧按各自闸门诚实处置）。
        """
        try:
            from neurova.api.endpoints.teams_api import getTeamRoster

            roster = getTeamRoster(str(teamId)) or {}
            for member in (roster.get("members_detail") or []):
                if str(member.get("user_id") or "") == str(agentId or ""):
                    return {
                        "user_id": str(member.get("user_id") or ""),
                        "name": str(member.get("name") or ""),
                        "role": str(member.get("role") or "member"),
                        "prompt": str(member.get("prompt") or ""),
                    }
        except Exception as exc:  # noqa: BLE001 - 名册读故障回退 None
            logger.debug("续跑点名成员读取失败: %s", exc)
        return None

    def _teamTenantId(self, teamId: Optional[str]) -> Optional[str]:
        """团队租户（部门根，§6.4）；无团队 / 读失败 → None（只按 run 租户判定）。"""
        tid = str(teamId or "").strip()
        if not tid:
            return None
        try:
            from neurova.api.endpoints.teams_api import getTeamRoster

            team = getTeamRoster(tid) or {}
            return resolve_tenant(team)
        except Exception:  # noqa: BLE001 - 读失败不猜租户，交由 run 租户判定
            return None

    def _initiatorIsPlatformAdmin(self) -> bool:
        """当前请求者是否平台 admin（users 表 role 单源；fail-closed 非 admin）。

        判定复用 approval_chain._deciderIsPlatformAdmin（同包既有实现，同读
        users 表 role 列；其模块未列本卡白名单不许改导出，故经惰性 import
        复用，不另写第二份 users 表判定）。
        """
        try:
            from neurova.core.identity_context import get_request_user_id

            userId = str(get_request_user_id() or "").strip()
            if not userId:
                return False
            from neurova.agent.approval_chain import _deciderIsPlatformAdmin

            return bool(_deciderIsPlatformAdmin(userId))
        except Exception:  # noqa: BLE001 - 判定失败按非 admin（fail-closed）
            return False

    def _resumeRejectReason(self, run: SubAgentRun, *, sameExecutor: bool,
                            modelChanged: bool, targetInstalled: bool,
                            currentTool: str, currentModel: str) -> str:
        """续跑被拒的诚实原因（D-B）：点名挡在哪个判定分支，并给下一步指引。"""
        snapshotTool = str(getattr(run, "executor_tool", "") or "")
        snapshotModel = str(getattr(run, "executor_model", "") or "")
        if not targetInstalled:
            return (f"目标执行体 {currentTool or '(未知)'} 当前未安装或不可用"
                    "（which 探测未命中）——请安装后重试、改派其他成员或重派全新任务")
        if not sameExecutor:
            return (f"执行体已从 {snapshotTool or '(未知)'} 切换为 "
                    f"{currentTool or '(未知)'}，且双方能力档未同时声明 "
                    "handoff_inject——不支持跨执行体交接续跑；请恢复原 executor "
                    "配置或重派全新任务")
        if modelChanged:
            return (f"模型已从 {snapshotModel or '(空)'} 变更为 "
                    f"{currentModel or '(空)'}，目标执行体能力档未声明 "
                    "model_switch_in_session——保守拒绝会话内换模型；请恢复原模型 "
                    "配置或重派全新任务")
        return ("该外部成员执行体能力档不支持续跑（无 session_reuse/resume 声明）"
                "——请重派全新任务或调整其 executor 配置")

    def _buildResumeHandoff(self, old: SubAgentRun, *, transfer_type: str = "subagent_result",
                            intro_label: str = "续跑衔接") -> tuple:
        """B2（参照系 ac 借鉴）：续跑/分支衔接升级为上下文传递工件。

        旧任务书 + 旧产出（report）作为两条历史条目，按预算物化 ContextHandoff
        并 inline 投递（替代旧 report[:4000] 裸截断——预算内完整衔接，省略
        如实记录）。返回 (inline_text, meta)；meta.failed=True 表示构建失败
        （预算不足等），调用方诚实降级（不静默截断）。report 为空 → ("", {})。
        事件留痕：context_transfer / context_transfer_failed 入 H-4 账本。

        transfer_type：登记的传递类型（续跑衔接=subagent_result 缺省；
        fork 分支衔接传 "fork"）。intro_label：任务书前缀的用途标注。
        """
        report = str(getattr(old, "report", "") or "").strip()
        oldTask = str(getattr(old, "task", "") or "").strip()
        if not report:
            return "", {}
        from neurova.agent.context_transfer import (
            ContextHandoffBudgetError,
            ContextSourcePoint,
            ContextTransfer,
            ContextTransferError,
            buildHandoff,
            markDelivery,
            renderInlinePrefix,
        )

        transfer = ContextTransfer(
            transfer_id=f"tr_{uuid.uuid4().hex[:12]}",
            type=transfer_type,
            source_point=ContextSourcePoint(
                thread_id=str(old.member_session_id or old.subagent_id or ""),
                run_id=str(old.subagent_id or ""),
            ),
        )
        items: List[Dict[str, Any]] = []
        if oldTask:
            items.append({
                "id": f"{old.subagent_id}:task", "role": "user", "content": oldTask,
            })
        items.append({
            "id": f"{old.subagent_id}:report", "role": "assistant", "content": report,
        })
        stateLabel = "失败前部分" if old.status == SUBAGENT_FAILED else "已完成部分"
        tokenCap = _handoffTokenCap()
        try:
            handoff = buildHandoff(
                transfer,
                thread_id=str(old.member_session_id or old.subagent_id or ""),
                target_run_id=None,
                strategy="delta_since_last_seen",
                items=items,
                token_cap=tokenCap,
                window_tokens=tokenCap,
            )
            prefix = renderInlinePrefix(handoff)
            markDelivery(handoff, "inline")
        except (ContextHandoffBudgetError, ContextTransferError) as exc:
            self._logRunEvent(old, "context_transfer_failed", {
                "reason": str(exc), "report_chars": len(report),
                "token_cap": tokenCap,
            })
            return "", {"failed": True, "reason": str(exc)}
        self._logRunEvent(old, "context_transfer", {
            "transfer_id": transfer.transfer_id,
            "handoff_id": handoff.handoff_id,
            "type": transfer.type,
            "strategy": handoff.strategy,
            "delivery": handoff.delivery_status,
            "omitted_item_ids": list(handoff.omitted_item_ids),
            "budget_tokens": handoff.budget_tokens,
            "budget_bytes": handoff.budget_bytes,
        })
        return (
            f"[{intro_label}] 这是上一次执行的产出（{stateLabel}），"
            f"供你衔接，不要从头重复：\n{prefix}"
        ), {
            "handoff_id": handoff.handoff_id,
            "transfer_id": transfer.transfer_id,
            "omitted": list(handoff.omitted_item_ids),
        }
