# -*- coding: utf-8 -*-
"""蜂群 SwarmDeliveryMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.swarm_support import SUBAGENT_COMPLETED, SUBAGENT_FINISHED_STATUSES, SubAgentRun
from neurova.agent.swarm_runtime import (
    _deliveryLedger,
    _mailOutbox,
)

logger = logging.getLogger(__name__)


class SwarmDeliveryMixin:
    """SwarmDeliveryMixin：状态仅来自 SwarmManager 实例。"""

    def _archive_to_pool(self, initiator_agent: Optional[Any], run: SubAgentRun) -> None:
        """池归档通道：把终态信封归档进发起者的上下文池（活水，按需召回）"""
        if initiator_agent is None or run.status != SUBAGENT_COMPLETED or not run.report:
            return
        try:
            from neurova.context_pool import ContextInput, ContextSource

            pool = getattr(initiator_agent, "context_pool", None)
            if pool is None:
                return
            content = (
                "[子Agent报告] "
                + json.dumps(self._uplinkEnvelope(run), ensure_ascii=False)
            )
            from neurova.collaboration.memory_scope import scope_from_metadata
            from neurova.core.turn_context import get_turn_chat_scope, get_turn_session_id

            session_id = run.session_id or get_turn_session_id()
            scope = get_turn_chat_scope() or scope_from_metadata({"session_id": session_id})
            add_kwargs: Dict[str, Any] = {"scope": scope}
            if session_id:
                add_kwargs["session_id"] = session_id
            pool.add_context(
                ContextInput(source=ContextSource.EXPERIENCE, content=content),
                **add_kwargs,
            )
            logger.info("Swarm: 子 Agent 终态信封已归档进发起者上下文池 (%s)", run.subagent_id)
        except Exception as e:  # noqa: BLE001 - 归档失败不影响返回
            logger.debug("Swarm: 报告归档失败: %s", e)

    def _uplinkEnvelope(self, run: SubAgentRun) -> Dict[str, Any]:
        """旁路上报的信封投影单源：关键信息 + 下钻指针，不含正文。

        正文有两个去处——主链路的 `to_dict()["report"]`（全文，同轮送达）与 member
        会话的 json（该子任务的全过程）。旁路再各抄一遍，就得为它发明长度尺度，
        那三处 `[:400]`/`[:2000]`/`[:300]` 的字面量正是这么长出来的。

        指针按 `agent_id` + `session_id` 二元组给：member 会话由写侧落在**子 Agent**
        的目录下，只带 session_id 的寻址会去主 Agent 的目录找一个不在那儿的地址。
        """
        return {
            "kind": "subagent_terminal",
            "subagent_id": run.subagent_id,
            "agent_id": run.agent_id,
            "agent_name": run.agent_name,
            "origin": run.origin,
            "depth": run.depth,
            "status": run.status,
            "cause": run.cause,
            # A1：终态可信度分级随信封上行——父侧/验收门据此决定是否需要复核
            "terminal_quality": getattr(run, "terminal_quality", ""),
            "error": run.error,
            "duration": run.duration,
            "model": run.model,
            "node_id": run.node_id,
            "execution_id": run.execution_id,
            "trace_id": run.trace_id,
            "parent_trace_id": run.parent_trace_id,
            "transcript": {
                "agent_id": run.agent_id,
                "session_id": run.member_session_id,
                "recall": (
                    f"recall_history(agent_id={run.agent_id}, "
                    f"session_id={run.member_session_id})"
                ),
            },
        }

    def _notifyParentMail(self, run: SubAgentRun) -> None:
        """终态回灌通道：把终态信封投递发起者会话的邮箱。

        投递点是**终态**而不是 `spawn()` 的返回处——后台派生返回那一刻子任务还没
        跑完，绑在返回处投不出终态；而报告在信封里只有一个键名 `report`
        （见 `SubAgentRun.to_dict()`），在下游猜键名正是本处取代的旧形态。
        失败/超时/取消同样投：终态沉默会让主 Agent 以为子任务还在跑。

        只认 chat 来源——workflow 派生的报告交给引擎的 `output`，它的 `session_id`
        只是事件广播目标，投进邮箱无人排空。
        """
        self.pushParentMail(run, "子Agent终态", self._uplinkEnvelope(run))

    def pushParentMail(self, run: SubAgentRun, tag: str, envelope: Dict[str, Any], priority: str = "normal") -> bool:
        """父会话邮箱投递的**唯一写点**（邮箱写点单源钉子：生产面只许 swarm.py 一处写）。

        终态回灌/卡死提醒/升级/结果提交/审批信封（P3-1）都经这里投递；
        仅 chat/team_dispatch 来源且有会话才投（workflow 的报告交引擎 output；
        room_collab 的报告经候选板/房间通道，房间会话无 loop 排空邮箱）；
        失败不影响调用方主流程（诚实 debug，不吞成无声）。
        `priority` 透传邮箱优先级队列（S2）：审批/升级类投递默认 high。

        B1 投递账本：嵌套派生（有父 run）的结果投递同步落投递单——入箱即
        claimed、入箱失败即 dispose 留痕；父 run 已终态时立即触发一次补投
        （catch-up），防"子结果到时父已收工"的静默丢失。
        """
        if run.origin not in ("chat", "team_dispatch") or not run.session_id:
            return False
        messageId = f"dlv_{uuid.uuid4().hex[:16]}"
        # A3 effect outbox：投递前先落持久意图（崩溃时内存账本/邮箱皆丢，意图仍在，
        # 启动对账按 messageId 重投——邮箱幂等去重，宁重不丢）。fail-open：outbox
        # 故障不阻断投递主流程（与下方投递单落账同纪律）。
        try:
            _mailOutbox().recordIntent(messageId, run.session_id, {
                "session_id": run.session_id,
                "message_id": messageId,
                "tag": tag,
                "envelope": envelope,
                "priority": priority,
            })
        except Exception as e:  # noqa: BLE001 - outbox 意图登记失败不阻断投递主流程
            logger.debug("Swarm: outbox 意图登记失败 (%s): %s", run.subagent_id, e)
        ticket = None
        parentRunId = str(getattr(run, "parent_subagent_id", "") or "")
        if parentRunId:
            try:
                ticket = _deliveryLedger().record(
                    run.subagent_id, parentRunId, tag, envelope, messageId,
                    generation=int(run.depth or 0),
                )
            except Exception as e:  # noqa: BLE001 - 投递单落账失败不阻断投递主流程
                logger.debug("Swarm: 投递单落账失败 (%s): %s", run.subagent_id, e)
        try:
            from neurova.agent.mailbox import get_agent_mailbox

            delivered = get_agent_mailbox().push(
                run.session_id,
                f"[{tag}] " + json.dumps(envelope, ensure_ascii=False),
                priority=priority,
                message_id=messageId,
            )
        except Exception as e:  # noqa: BLE001 - 投递失败不影响主流程
            logger.debug("Swarm: 父会话邮箱投递失败 (%s): %s", run.subagent_id, e)
            delivered = False
        if delivered:
            # A3：投递成功即销账 outbox 意图；销账失败留 pending，启动对账重投
            # （重投同 messageId 被邮箱幂等去重，宁重不丢）。fail-open 同上。
            try:
                _mailOutbox().markDelivered(messageId)
            except Exception as e:  # noqa: BLE001 - outbox 销账失败不阻断投递主流程
                logger.debug("Swarm: outbox 意图销账失败 (%s): %s", messageId, e)
        if ticket is not None:
            if delivered:
                _deliveryLedger().claim(ticket["ticket_id"])
            else:
                try:
                    _deliveryLedger().dispose(ticket["ticket_id"], "mailbox_push_failed")
                except Exception as e:  # noqa: BLE001 - 处置留痕失败仅记调试
                    logger.debug("Swarm: 投递单处置失败 (%s): %s", ticket["ticket_id"], e)
        if delivered and parentRunId:
            with self._lock:
                parentRun = self._runs.get(parentRunId)
            if parentRun is not None and parentRun.status in SUBAGENT_FINISHED_STATUSES:
                self._deliveryCatchUp(parentRunId)
        return delivered

    def _deliveryCatchUp(self, parent_run_id: str) -> List[Dict[str, Any]]:
        """父 run 终结时对其名下未销账投递单补投一次（B1）。

        补投走同一会话邮箱（高优先级、独立 messageId 防邮箱幂等去重吞件），
        信封带 ``delivery_catchup`` 标记供消费方识别；无投递通道（父 run 无
        会话）则显式 dispose 留痕，不静默悬挂。
        """
        with self._lock:
            parentRun = self._runs.get(str(parent_run_id or ""))
        if parentRun is None or not parentRun.session_id:
            for stale in _deliveryLedger().pendingForParent(parent_run_id):
                try:
                    _deliveryLedger().dispose(stale["ticket_id"], "parent_run_finished_no_channel")
                except Exception as e:  # noqa: BLE001 - 处置留痕失败仅记调试
                    logger.debug("Swarm: 补投前处置失败 (%s): %s", stale["ticket_id"], e)
            return []

        def _deliver(ticket: Dict[str, Any]) -> bool:
            from neurova.agent.mailbox import get_agent_mailbox

            catchupEnvelope = dict(ticket.get("envelope") or {})
            catchupEnvelope["delivery_catchup"] = True
            return get_agent_mailbox().push(
                parentRun.session_id,
                f"[{ticket.get('tag') or '子Agent结果'}·补投] "
                + json.dumps(catchupEnvelope, ensure_ascii=False),
                priority="high",
                message_id=f"{ticket.get('message_id')}-cu",
            )

        return _deliveryLedger().catchUp(parent_run_id, _deliver)

    def recordEscalation(
        self, run: SubAgentRun, reason: str, question: str = "", severity: str = "normal",
        suggestedAction: str = "", actionNote: str = "",
    ) -> Dict[str, Any]:
        """记录子代理升级，并把升级信封投递发起者会话邮箱（主代理/用户可见）。

        P2-5（评测报告 G-8）：升级带建议处置动作（clarify/reassign/revise_dependency/
        retry），主代理据此走结构化闭环而不是自由发挥。
        """
        run.escalation = {
            "reason": str(reason or ""),
            "question": str(question or ""),
            "severity": str(severity or "normal"),
            "suggested_action": str(suggestedAction or ""),
            "action_note": str(actionNote or ""),
            "at": time.time(),
        }
        envelope = {
            "kind": "escalate",
            "subagent_id": run.subagent_id,
            "agent_id": run.agent_id,
            "agent_name": run.agent_name,
            "task": run.task,
            "reason": run.escalation["reason"],
            "question": run.escalation["question"],
            "severity": run.escalation["severity"],
            "suggested_action": run.escalation["suggested_action"],
            "action_note": run.escalation["action_note"],
        }
        self._logRunEvent(run, "escalated", {
            "reason": run.escalation["reason"], "severity": run.escalation["severity"],
            "suggested_action": run.escalation["suggested_action"],
        })
        self.pushParentMail(run, "子Agent升级", envelope, priority="high")
        # S9：run 关联协作房间时，升级同步上墙（人在环闭环的房间呈现面）
        try:
            from neurova.agent.approval_chain import notifyRoomEscalation

            notifyRoomEscalation(run, envelope)
        except Exception as e:  # noqa: BLE001 - 房间投递失败不影响升级主流程
            logger.debug("Swarm: 升级房间投递失败 (%s): %s", run.subagent_id, e)
        return envelope

    def recordSubmittedResult(
        self, run: SubAgentRun, summary: str, status: str = "success"
    ) -> Dict[str, Any]:
        """记录子代理的结构化结果提交，并投递发起者会话邮箱。"""
        run.submitted_result = {
            "summary": str(summary or ""),
            "status": str(status or "success"),
            "at": time.time(),
        }
        if str(summary or "").strip():
            run.report = str(summary)
        envelope = {
            "kind": "submit_result",
            "subagent_id": run.subagent_id,
            "agent_id": run.agent_id,
            "agent_name": run.agent_name,
            "task": run.task,
            "summary": run.submitted_result["summary"],
            "status": run.submitted_result["status"],
        }
        self._logRunEvent(run, "result_submitted", {"status": run.submitted_result["status"]})
        self.pushParentMail(run, "子Agent结果", envelope)
        return envelope
