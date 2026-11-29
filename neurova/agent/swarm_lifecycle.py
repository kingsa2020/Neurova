# -*- coding: utf-8 -*-
"""蜂群 SwarmLifecycleMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_ACTIVE_STATUSES, SUBAGENT_FAILED, SUBAGENT_FINISHED_STATUSES, SUBAGENT_PENDING, SUBAGENT_STATUSES, SubAgentRun, replayRunTailStatus, transitionRun
from neurova.core.agent_run_ledger import SUBAGENT_CAUSE_CANCELLED
from neurova.agent.swarm_runtime import (
    _eventStore,
    _runQueue,
)

logger = logging.getLogger(__name__)


class SwarmLifecycleMixin:
    """SwarmLifecycleMixin：状态仅来自 SwarmManager 实例。"""

    def status(self, subagent_id: str) -> Dict[str, Any]:
        """查询子 Agent 运行状态

        P1（2026-09-10）：subagent_id 可省略——前台 spawn 被工具层转后台时，
        信封里的 task_id（bg_xxx）查不了 swarm 记录，主 agent 需按最近列表
        主动轮询。列表与精确查询都给 report 全文（本工具是主链路，正文不砍），
        体量由条数界定，不按字面量截断长度。
        """
        if not (subagent_id or "").strip():
            return {
                "status": "list",
                "runs": self.list_all(limit=10),
                "hint": "最近派生的子 Agent（新→旧，report 全文）；精确查询请传 subagent_id",
            }
        with self._lock:
            run = self._runs.get(subagent_id)
            blocked = self._blocked.get(subagent_id)
        if run is None and blocked is None:
            return {"error": f"未找到子 Agent 运行记录: {subagent_id}"}
        if run is None:
            return dict(blocked)
        result = run.to_dict()
        # B4 管理面：排队中的 run 随状态投影透出队列位次（0=不在队列）。
        result["queue_position"] = _runQueue().position(subagent_id)
        return result

    def list_active(self) -> List[Dict[str, Any]]:
        """列出未结束的子 Agent 运行"""
        with self._lock:
            runs = [r for r in self._runs.values() if r.status in SUBAGENT_ACTIVE_STATUSES]
        return [r.to_dict() for r in runs]

    def list_all(self, limit: int = 50) -> List[Dict[str, Any]]:
        """列出全部运行记录（新→旧）"""
        with self._lock:
            runs = sorted(self._runs.values(), key=lambda r: r.started_at, reverse=True)
        return [r.to_dict() for r in runs[:limit]]

    def _runLineage(self, run: SubAgentRun) -> Dict[str, Any]:
        """F5 谱系投影：事件写入时现算（不落存储字段，设计文档 §3.5）。

        agent_path 沿 ``parent_subagent_id`` 在内存 run 表上溯、根→叶顺序；
        父 run 已被逐出/不在内存时其 id 仍入路径（谱系不断链）；
        限深 16、访问集防环。
        """
        chain: List[str] = []  # 叶→根
        visited: set = set()
        cursor: Optional[SubAgentRun] = run
        while cursor is not None and len(chain) < self.LINEAGE_WALK_LIMIT:
            sid = str(cursor.subagent_id or "")
            if not sid or sid in visited:
                break
            visited.add(sid)
            chain.append(sid)
            parentId = str(getattr(cursor, "parent_subagent_id", "") or "")
            if not parentId or parentId in visited:
                break
            parent = self._runs.get(parentId)
            if parent is None:
                # 父 run 不在内存（已逐出/跨进程）：id 仍入路径后停止上溯
                chain.append(parentId)
                visited.add(parentId)
                break
            cursor = parent
        chain.reverse()  # 根→叶
        return {
            "tenant_id": run.tenant_id,
            "team_id": run.team_id,
            "project_id": run.project_id,
            "room_id": run.room_id,
            "depth": run.depth,
            "parent_subagent_id": run.parent_subagent_id,
            "agent_path": chain,
            "trace_id": run.trace_id,
            "parent_trace_id": run.parent_trace_id,
        }

    def _logRunEvent(self, run: SubAgentRun, eventType: str,
                     payload: Optional[Dict[str, Any]] = None) -> None:
        """run 生命周期事件入归档；fail-open（归档故障不阻断蜂群主流程）。

        F5：全部 run 事件统一携带 lineage 谱系（spawned/started/terminal/
        cancelled/tool_call/member_chunk/permission_decided… 自动带上）。
        A2：同事件镜像进全局事件库（全局单调 seq，重放/快照协议用）——
        JSONL 账本仍是一手事实源，镜像 fail-open 不阻断主流程。
        """
        # A5 终态助推：terminal 事件是全部终态迁移的统一收口（成败/超时/取消/
        # 队列取消都从这里落）——在此把下次结算扫掠提前（开关开才调度，fail-open）。
        if eventType == "terminal":
            self._scheduleSettleBoost()
        try:
            from neurova.agent.swarm_event_log import appendRunEvent

            eventId = appendRunEvent(
                run.subagent_id, eventType, payload,
                causationId=getattr(run, "last_event_id", ""),
                lineage=self._runLineage(run),
            )
            run.last_event_id = eventId
            try:
                _eventStore().append(
                    str(run.subagent_id or ""), eventType,
                    dict(payload or {}), event_id=str(eventId or ""),
                )
            except Exception as mirrorError:  # noqa: BLE001 - 镜像 fail-open
                logger.debug("Swarm: 事件库镜像失败 (%s/%s): %s",
                             run.subagent_id, eventType, mirrorError)
        except Exception as e:  # noqa: BLE001
            logger.debug("Swarm: 事件归档失败 (%s/%s): %s", run.subagent_id, eventType, e)

    def runEvents(self, subagent_id: str) -> Dict[str, Any]:
        """H-4 读侧：按 run 取事件账本（事件因果链完整保留；账本独立于内存
        逐出——run 被逐出后仍可查）。未知/无事件的 run 返回空列表。"""
        sid = str(subagent_id or "").strip()
        from neurova.agent.swarm_event_log import readRunEvents

        events = readRunEvents(sid) if sid else []
        return {"subagent_id": sid, "count": len(events), "events": events}

    def memberSurface(self, subagentId: str):
        """C2 接线（G3 收敛面）：按 subagent_id 解析成员操作面（读面共用单点）。

        run 在内存台账 → ``NeuacpMemberSurface.forRun``（能力档来自名册现值/
        spawn 快照）；已逐出的存量 run → 以最小标识 run 补位（事件账本读数
        不依赖名册档，读数行为与逐出前一致）。未知 id 也返回面——账本读侧对
        未知 run 返回空列表（与 runEvents 同口径），写操作由各面按缺标识诚实
        失败（如 rollback 缺 agent_id/member_session_id）。
        """
        from neurova.agent.neuacp.adapter_surface import NeuacpMemberSurface

        sid = str(subagentId or "").strip()
        with self._lock:
            run = self._runs.get(sid)
        if run is None:
            run = SubAgentRun(subagent_id=sid)
        return NeuacpMemberSurface.forRun(run)

    def settleIdleRuns(self, *, now_ts: Optional[float] = None,
                       force: bool = False) -> Dict[str, Any]:
        """A5：闲置终态 run 自动收敛。三个驱动入口：

        - 时钟驱动：TaskScheduler 每小时 job（开关开才挂，默认关）；
        - 显式驱动：``settleIdleRunsNow()``（admin 端点 POST /v1/swarm-queue/settle），
          ``force=True`` 不受开关限制；
        - 终态助推：run 落终态时把下次扫掠提前（``_settleBoostTick`` 到期即跑）。

        结算语义按本仓状态机裁剪：completed/failed 已是终态且无出边，**不新增
        "settled" 状态词**——结算动作 = 把闲置超阈值的终态 run 从内存台账逐出
        （事件/帧/归档账本在磁盘，逐出后仍可查）并留痕 `auto_settled` 事件。
        护栏与阈值判定单源在 run_settlement.evaluateSettlement（任何驱动都不豁免）；
        开关 NEUROVA_SWARM_AUTO_SETTLE 默认关（D-C 拍板），阈值
        NEUROVA_SWARM_SETTLE_IDLE_DAYS 默认 3 天。
        """
        from neurova.agent.run_settlement import (
            SettlementCandidate,
            readSettleSettings,
            sweep,
        )

        enabled, idleDays = readSettleSettings()
        if not enabled and not force:
            return {"enabled": False, "settled": [], "skipped": [], "failed": []}
        now = float(now_ts) if now_ts is not None else time.time()
        candidates: List[Any] = []
        with self._lock:
            runs = list(self._runs.values())
        for run in runs:
            if run.status not in SUBAGENT_FINISHED_STATUSES:
                continue
            finishedAt = float(getattr(run, "finished_at", 0) or 0)
            candidates.append(SettlementCandidate(
                subagent_id=str(run.subagent_id or ""),
                status=str(run.status or ""),
                last_activity_at=finishedAt,
                guards={
                    "active_run": False,   # 已终态
                    "pending_approval": any(
                        str((entry or {}).get("status") or "") == "pending"
                        for entry in (getattr(run, "approvals", None) or [])
                    ),
                    "pinned": False,           # 本仓 run 无置顶概念
                    "explicit_override": False,
                    "queued_turn": False,      # 终态 run 无排队轮
                    "snoozed": False,          # 本仓 run 无 snooze 概念
                    "background_work": False,  # 终态即后台工作已收口
                    "grace_period": bool(finishedAt) and (now - finishedAt) < 120.0,
                },
            ))

        def _settle(subagentId: str) -> None:
            with self._lock:
                run = self._runs.pop(subagentId, None)
            if run is not None:
                self._logRunEvent(run, "auto_settled", {
                    "idle_days": idleDays,
                    "status": run.status,
                    "finished_at": run.finished_at,
                })

        return sweep(candidates, now_ts=now, idle_days=idleDays, settle_fn=_settle)

    def settleIdleRunsNow(self, *, now_ts: Optional[float] = None) -> Dict[str, Any]:
        """A5 显式驱动：管理面（POST /v1/swarm-queue/settle）显式触发一次结算。

        不受 NEUROVA_SWARM_AUTO_SETTLE 默认关限制——admin 显式调用即执行；
        九重护栏与闲置阈值照常生效（force 只越过开关，不豁免护栏）。
        返回结算结果三桶（settled/skipped/failed）。
        """
        return self.settleIdleRuns(now_ts=now_ts, force=True)

    def _scheduleSettleBoost(self) -> None:
        """A5 终态助推：run 落终态且开关开时，把下次扫掠提前 60s。

        TaskScheduler 只支持固定周期 job（addSystemJob=IntervalTrigger，无一次性
        job），故用「到期时间戳」模式：这里只更新 _nextSweepDue（多次终态取最早
        到期）并确保 60s 轻量 job 在册；到点扫掠由 _settleBoostTick 执行。全程
        fail-open：助推注册失败不阻断终态事件归档。
        """
        try:
            from neurova.agent.run_settlement import (
                SETTLE_BOOST_DELAY_SECONDS,
                SETTLE_BOOST_JOB_ID,
                readSettleSettings,
            )

            if not readSettleSettings()[0]:
                return
            now = time.time()
            with self._lock:
                due = now + SETTLE_BOOST_DELAY_SECONDS
                if self._nextSweepDue <= 0 or due < self._nextSweepDue:
                    self._nextSweepDue = due
                alreadyRegistered = self._settleBoostJobRegistered
                self._settleBoostJobRegistered = True
            if not alreadyRegistered:
                from neurova.agent.scheduler import get_scheduler

                get_scheduler().addSystemJob(
                    self._settleBoostTick, SETTLE_BOOST_JOB_ID,
                    int(SETTLE_BOOST_DELAY_SECONDS))
        except Exception as boostError:  # noqa: BLE001 - 助推失败不阻断终态落账
            logger.debug("Swarm: 终态助推调度失败: %s", boostError)

    def _settleBoostTick(self) -> None:
        """A5 终态助推的 60s 轻量 job：到点查 _nextSweepDue，到期即跑一轮结算。"""
        now = time.time()
        with self._lock:
            due = self._nextSweepDue
            if due <= 0 or now < due:
                return
            self._nextSweepDue = 0.0  # 到期消费，跑完不重复助推
        try:
            self.settleIdleRuns()
        except Exception as tickError:  # noqa: BLE001 - 助推扫掠失败不炸调度线程
            logger.debug("Swarm: 终态助推扫掠失败: %s", tickError)

    def runFrames(self, subagent_id: str, afterSeq: int = 0,
                  limit: int = 1000) -> Dict[str, Any]:
        """F2 帧账本读侧（管理器统一入口，镜像 runEvents 形态）：按 seq 游标
        回放一手帧流（原生帧脱敏后留痕，读逻辑单源在 frame_log.readFrames）。
        未知/无帧的 run 返回空列表。"""
        sid = str(subagent_id or "").strip()
        from neurova.agent.neuacp.frame_log import readFrames

        frames = readFrames(sid, afterSeq=afterSeq, limit=limit) if sid else []
        return {"subagent_id": sid, "count": len(frames), "frames": frames}

    def reconcileRunFromEvents(self, subagent_id: str,
                               tailOverride: str = "") -> Dict[str, Any]:
        """S3 启动收敛增强：用事件账本末态校正内存 run 的漂移（补强，不替代台账）。

        内存无此 run → 如实报告（重启后常态，不凭账本复活对象）；一致 → noop；
        漂移 → 按账本末态直改并落一条 status_corrected 事件留痕。校正不是生命
        周期迁移（重启期间账本可能推进到迁移表不可达的跳变，如 running→completed
        的跨相位补账），故不走 transitionRun，但必须留痕可查。

        `tailOverride`：调用方已重放/归一化好的末态（启动收敛入口
        reconcileSwarmRunsAtStartup 传入，免二次读账本）；缺省现场重放。
        """
        sid = str(subagent_id or "").strip()
        tail = str(tailOverride or "").strip() or replayRunTailStatus(sid)
        with self._lock:
            run = self._runs.get(sid)
            if run is None:
                return {"subagent_id": sid, "corrected": False,
                        "reason": "not_in_memory", "event_tail_status": tail}
            if tail not in SUBAGENT_STATUSES:
                return {"subagent_id": sid, "corrected": False,
                        "reason": "no_event_tail" if not tail else "invalid_tail_status",
                        "status": run.status, "event_tail_status": tail}
            if run.status == tail:
                return {"subagent_id": sid, "corrected": False, "reason": "consistent",
                        "status": run.status, "event_tail_status": tail}
            before = run.status
            run.status = tail
            self._logRunEvent(run, "status_corrected",
                              {"from": before, "to": tail, "cause": "event_log_replay"})
            return {"subagent_id": sid, "corrected": True, "from": before, "to": tail}

    def pendingBackgroundForSession(self, session_id: Optional[str]) -> Dict[str, Any]:
        """H-2 机械完成闸门的判定输入：本会话还有哪些蜂群后台工作未清。

        活跃 run（pending/running/in_review，按发起会话过滤）+ 尚未回灌送达的
        邮箱件。供 loop 主出口在宣告完成前核账——发现而不裁决。
        """
        sid = str(session_id or "")
        active: List[Dict[str, Any]] = []
        with self._lock:
            for r in self._runs.values():
                if r.status in SUBAGENT_ACTIVE_STATUSES and r.session_id == sid:
                    active.append({
                        "subagent_id": r.subagent_id,
                        "status": r.status,
                        "task": (r.task or "")[:80],
                    })
        mailboxPending = 0
        if sid:
            try:
                from neurova.agent.mailbox import get_agent_mailbox

                mailboxPending = get_agent_mailbox().pending(sid)
            except Exception:  # noqa: BLE001 - 邮箱不可用不阻断核账
                pass
        return {
            "active": active,
            "mailbox_pending": mailboxPending,
            "pending": bool(active or mailboxPending),
        }

    def integrationReport(self) -> Dict[str, Any]:
        """P2-4（评测报告 G-6）：集成前核对面——各子任务验收/评审/依赖状态一览。

        η 门语义的读面：integration_ready=True 表示当前没有挂账的 blocker
        （失败/未验收/评审未过/依赖未满足的子任务）；主任务集成前应清零 blockers。
        """
        with self._lock:
            runs = list(self._runs.values())
            blocked = [dict(b) for b in self._blocked.values()]
        subtasks: List[Dict[str, Any]] = []
        blockers: List[Dict[str, Any]] = []
        for run in runs:
            acceptance = run.acceptance or {}
            review = run.review or {}
            item = {
                "subagent_id": run.subagent_id,
                "task": (run.task or "")[:80],
                "status": run.status,
                "cause": run.cause,
                "acceptance": acceptance.get("achieved"),
                "review": review.get("passed"),
            }
            subtasks.append(item)
            if run.status == SUBAGENT_FAILED:
                # 任何未成功收尾的子任务都是集成挂账（无论成因：执行失败/验收不达标/
                # 评审未过/依赖断供）——集成前必须逐一处置
                blockers.append({
                    "subagent_id": run.subagent_id,
                    "reason": run.cause or "failed",
                    "detail": (run.error or "")[:200],
                })
        for b in blocked:
            blockers.append({
                "subagent_id": b.get("subagent_id", ""),
                "reason": "dependencies_unsatisfied",
                "detail": f"等待依赖: {b.get('deps', [])}",
            })
        board = self._candidates.snapshot()
        candidatesSource = "live"
        if not board["candidates"] and not board["conflicts"]:
            # P2-3 兜底（拍板 D-C）：内存板为空（重启/他进程场景）时以 H-4 账本
            # 重放投影补齐——账本仍是唯一持久层，这里只读不写、不建第二事实源，
            # 不改候选板 CAS 语义与判定权（处置仍只认内存板）。
            try:
                from neurova.agent.candidate_projection import projectCandidateBoard
                from neurova.agent.swarm_event_log import readRunEvents

                sids = [r.subagent_id for r in runs]
                replay = projectCandidateBoard(
                    {sid: readRunEvents(sid) for sid in sids if sid})
                if replay["candidates"] or replay["conflicts"]:
                    board = {"revision": replay["revision"],
                             "candidates": replay["candidates"],
                             "conflicts": replay["conflicts"]}
                    candidatesSource = "replay"
            except Exception as e:  # noqa: BLE001 - 投影故障不阻断核对面（留 debug 痕）
                logger.debug("Swarm: 候选重放投影失败（按内存空板报告）: %s", e)
        return {
            "integration_ready": not blockers,
            "blockers": blockers,
            "blocked_count": len(blocked),
            "subtasks": subtasks,
            # S4 结果候选制：集成版本（CAS 基准）、在途/已裁候选、冲突清单
            "revision": board["revision"],
            "candidates": board["candidates"],
            "conflicts": board["conflicts"],
            # P2-3：候选来源——live=内存板单源；replay=H-4 账本重放投影（内存板空时）
            "candidates_source": candidatesSource,
        }

    def _registerRunQueue(self, run: SubAgentRun) -> None:
        """B4：run 入排队管理面（与 spawned 事件同点登记；fail-open 不阻断派生）。"""
        try:
            _runQueue().enqueue(run.subagent_id, run.task)
        except Exception as e:  # noqa: BLE001 - 队列登记失败不阻断派生主流程
            logger.debug("Swarm: 队列登记失败 (%s): %s", run.subagent_id, e)

    def runQueueSnapshot(self) -> List[Dict[str, Any]]:
        """排队 run 有序快照（B4 管理面读数：优先级降序+同级先来先服务，位次从 1 起）。"""
        return _runQueue().snapshot()

    def setRunQueuePriority(self, subagent_id: str, priority: str) -> int:
        """调整排队 run 的优先级（B4），返回调整后的新位次；不在队显式 KeyError。"""
        return _runQueue().setPriority(subagent_id, priority)

    def cancelQueuedRun(self, subagent_id: str) -> Dict[str, Any]:
        """取消排队 run（B4）：出队留痕 + run 判 failed（cause=subagent_cancelled）。

        仅对仍在队列中的 run 生效（不在队 KeyError）；已开跑/终态的 run 不在
        队列，走既有 cancelRun 通道。取消是诚实终态：落 status_changed/terminal
        事件与台账口径一致。
        """
        entry = _runQueue().cancelQueued(subagent_id)
        with self._lock:
            run = self._runs.get(subagent_id)
        if run is not None and run.status == SUBAGENT_PENDING:
            run.cancel_note = "队列管理面取消"
            transitionRun(run, SUBAGENT_FAILED, cause=SUBAGENT_CAUSE_CANCELLED)
            run.cause = SUBAGENT_CAUSE_CANCELLED
            run.error = "subagent_cancelled（队列管理面取消；任务未执行，可直接重派）"
            run.finished_at = time.time()
            self._logRunEvent(run, "terminal", {
                "status": run.status, "cause": run.cause,
                "terminal_quality": getattr(run, "terminal_quality", ""),
                "error": run.error, "duration_ms": round(run.duration * 1000, 3),
            })
        return entry

    def editRunTask(self, subagent_id: str, new_task: str) -> Dict[str, Any]:
        """任务书修订（B4）：排队中改写任务书（requeued）；在跑经 steer 队列注入
        （steered）；两者都不可能时诚实拒绝（rejected，带原因）。"""
        from neurova.core.steer_queue import get_steer_queue

        with self._lock:
            run = self._runs.get(subagent_id)
        memberSession = str(getattr(run, "member_session_id", "") or "") if run is not None else ""

        def _steer(sid: str, text: str) -> bool:
            return bool(memberSession) and get_steer_queue().push(memberSession, text)

        result = _runQueue().editTask(subagent_id, new_task, steer_fn=_steer)
        if result.get("mode") == "requeued" and run is not None:
            run.task = new_task  # 排队任务书改写同步回 run（状态投影一致）
        return result
