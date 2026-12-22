# -*- coding: utf-8 -*-
"""蜂群 SwarmCandidatesMixin 领域实现。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from neurova.agent.agent_identity import resolveAgentId
from neurova.agent.swarm_support import SubAgentRun
from neurova.agent.swarm_runtime import (
    EVENT_ERROR_SUMMARY_CHARS,
    EVENT_TASK_SUMMARY_CHARS,
    MERGE_APPROVAL_LEVEL_ENV,
)

logger = logging.getLogger(__name__)


class SwarmCandidatesMixin:
    """SwarmCandidatesMixin：状态仅来自 SwarmManager 实例。"""

    def _submitResultCandidate(self, run: SubAgentRun, report: str):
        """member 结果回传先落候选（submitted）——不直接定案。

        artifactKeys 取自 TaskUnit.artifactOwnership（该结果主张触碰的产物/记忆键）；
        同 key 同基准的候选在提交时即互相标记冲突（都保留），并升级人工裁决。
        """
        from neurova.agent.candidate_merge import artifactKeysFromOwnership

        unit = run.task_unit or {}
        keys = artifactKeysFromOwnership(str(unit.get("artifactOwnership") or ""))
        candidate = self._candidates.submitCandidate(
            runId=run.subagent_id, content=report, artifactKeys=keys)
        self._logRunEvent(run, "candidate_submitted", {
            "candidate_id": candidate.candidateId,
            "base_revision": candidate.baseRevision,
            "artifact_keys": keys,
        })
        # S9：候选提交事件上墙（人工可拦截的产品面）
        self._notifyRoomCandidateSafe(run, "submitted", candidate.candidateId,
                                      detail=f"baseRevision={candidate.baseRevision}")
        if candidate.conflictWith:
            self._logRunEvent(run, "candidate_conflict_flagged", {
                "candidate_id": candidate.candidateId,
                "conflict_with": list(candidate.conflictWith),
            })
            self._notifyRoomCandidateSafe(run, "conflict", candidate.candidateId,
                                          detail=f"冲突对象 {list(candidate.conflictWith)}")
            self.recordEscalation(
                run, reason="merge_conflict",
                question=f"候选 {candidate.candidateId} 与 {list(candidate.conflictWith)}"
                         " 主张同一产物且基准版本相同，需人工裁决采纳哪份",
                severity="high", suggestedAction="clarify")
        return candidate

    def _notifyRoomCandidateSafe(self, run: SubAgentRun, status: str,
                                 candidateId: str, detail: str = "") -> None:
        """候选状态事件投协作房间（run 无房间时为空操作；故障不上抛）。"""
        try:
            from neurova.agent.approval_chain import notifyRoomCandidate

            notifyRoomCandidate(run, status, candidateId, detail=detail)
        except Exception as e:  # noqa: BLE001 - 房间呈现失败不影响候选主流程
            logger.debug("Swarm: 候选事件房间投递失败 (%s/%s): %s",
                         candidateId, status, e)

    def _rejectCandidateForRun(self, run: SubAgentRun, candidate, reason: str) -> None:
        """验收/评审驳回：候选置 reviseRequired（回炉走既有链），事件留痕。"""
        try:
            self._candidates.markReviseRequired(candidate.candidateId, reason)
        except Exception as e:  # noqa: BLE001 - 候选板故障不改写验收结论
            logger.debug("Swarm: 候选置 reviseRequired 失败 (%s): %s",
                         candidate.candidateId, e)
        self._logRunEvent(run, "candidate_revise_required", {
            "candidate_id": candidate.candidateId,
            "reason": str(reason or "")[:EVENT_ERROR_SUMMARY_CHARS],
        })

    def _patchTargetFromTaskUnit(self, run: SubAgentRun) -> str:
        """任务书工件所有权 → 代码补丁目标（首个仓库路径键；无则空串）。

        artifactOwnership 是人写自由文本（如 "neurova/context/rules_sections.py、
        记忆:auth"）：记忆键不是代码补丁目标，只有形似仓库相对路径（含 / 或 .）
        的键才可作为 PR patch 目标——粗筛宁可漏配不可误指。
        """
        from neurova.agent.candidate_merge import artifactKeysFromOwnership

        unit = run.task_unit or {}
        for key in artifactKeysFromOwnership(str(unit.get("artifactOwnership") or "")):
            patchTarget = key.strip()
            if not patchTarget or patchTarget.startswith(("记忆:", "记忆：", "memory:")):
                continue
            if "/" in patchTarget or "." in patchTarget:
                return patchTarget
        return ""

    def _proposeExternalPatchForRun(
            self, run: SubAgentRun, initiator_agent: Optional[Any], candidate: Any) -> None:
        """P2-2：外部成员（neuacp）合入成功的代码产出 → 演化提案通道。

        触发条件（全部满足才提交）：本 run 由外部编码成员执行（_externalAdapters
        在册）+ 任务书工件所有权指名了仓库路径目标。提交经 submitExternalPatch
        单一入口（沙箱校验 + 禁改/白名单预检 + 双 gate 不变）；proposer 取宿主
        agent 的 self_improvement_proposer——外部成员不在 agent 池，提案落在
        发起方的演化台账，lineage 记宿主 agent_id + 本 run id。
        不阻断主链：此处候选已合入、run 已定案 completed，提案通道任何异常
        （拒绝/503/校验失败）只记 external_patch_proposal_failed 事件留痕，
        不改写终态、不影响结算。
        """
        targetFile = ""
        try:
            if run.subagent_id not in self._externalAdapters:
                return
            targetFile = self._patchTargetFromTaskUnit(run)
            if not targetFile:
                return
            from neurova.evolution.rsi.external_candidate_bridge import submitExternalPatch

            proposer = getattr(
                getattr(initiator_agent, "rsi_orchestrator", None),
                "self_improvement_proposer", None,
            )
            proposalId = submitExternalPatch(
                agentId=resolveAgentId(initiator_agent),
                targetFile=targetFile,
                patchContent=candidate.content,
                description=run.task[:EVENT_TASK_SUMMARY_CHARS],
                runContext={"runId": run.subagent_id, "tenantId": run.tenant_id},
                executorId=str(getattr(run, "agent_id", "") or ""),
                proposer=proposer,
            )
            self._logRunEvent(run, "external_patch_proposed", {
                "proposal_id": proposalId,
                "target_file": targetFile,
                "candidate_id": candidate.candidateId,
            })
        except Exception as e:  # noqa: BLE001 - 提案通道故障不改写已定案的主链
            self._logRunEvent(run, "external_patch_proposal_failed", {
                "error": str(e)[:EVENT_ERROR_SUMMARY_CHARS],
                "target_file": targetFile,
                "candidate_id": getattr(candidate, "candidateId", ""),
            })

    def _recordExternalCandidateOutcome(
        self, run: SubAgentRun, *, survived: bool
    ) -> None:
        """P4-2：外部成员候选合入/失败写执行体能力画像（只观测，不淘汰）。"""
        if run.subagent_id not in self._externalAdapters:
            return
        executorId = str(getattr(run, "agent_id", "") or "")
        if not executorId:
            return
        try:
            from neurova.evolution.harnessn.capability import (
                get_shared_capability_ledger,
            )

            get_shared_capability_ledger().recordOutcome(
                executorId, survived=bool(survived), source="swarm"
            )
        except Exception as e:  # noqa: BLE001 - 画像写失败不改写候选/合入结论
            logger.debug("Swarm: 执行体能力画像写入失败 (%s): %s", executorId, e)

    async def _mergeCandidateForRun(self, run: SubAgentRun, candidate) -> Dict[str, Any]:
        """主侧合入候选：审批链分级（默认 L0 自动留痕）+ CAS；冲突升级人工裁决。

        Returns:
            merged=True → 已合入（run 可定案 completed）；
            merged=False → cause=merge_conflict/merge_blocked/merge_failed，
            候选保留在板上，run 如实判失败（结果未入集成）。
        """
        from neurova.agent.candidate_merge import (
            CandidateConflictError,
            CandidateMergeError,
        )

        approved, approvalNote = await self._approveMerge(run, candidate)
        if not approved:
            self._recordExternalCandidateOutcome(run, survived=False)
            return {"merged": False, "cause": "merge_blocked",
                    "error": f"结果合入未获准（{approvalNote}）；候选保留待人工处置"}
        try:
            outcome = self._candidates.mergeCandidate(candidate.candidateId)
        except CandidateConflictError as e:
            self._logRunEvent(run, "candidate_conflict", {
                "candidate_id": candidate.candidateId,
                "detail": str(e)[:EVENT_ERROR_SUMMARY_CHARS],
            })
            self._notifyRoomCandidateSafe(run, "conflict", candidate.candidateId,
                                          detail=str(e)[:EVENT_ERROR_SUMMARY_CHARS])
            self.recordEscalation(
                run, reason="merge_conflict",
                question=f"候选 CAS 合入冲突：{e}",
                severity="high", suggestedAction="clarify")
            self._recordExternalCandidateOutcome(run, survived=False)
            return {"merged": False, "cause": "merge_conflict",
                    "error": f"结果合入冲突（候选已保留并升级人工裁决）：{e}"}
        except CandidateMergeError as e:
            self._logRunEvent(run, "candidate_merge_rejected", {
                "candidate_id": candidate.candidateId,
                "detail": str(e)[:EVENT_ERROR_SUMMARY_CHARS],
            })
            self._notifyRoomCandidateSafe(run, "merge_failed", candidate.candidateId,
                                          detail=str(e)[:EVENT_ERROR_SUMMARY_CHARS])
            self._recordExternalCandidateOutcome(run, survived=False)
            return {"merged": False, "cause": "merge_failed",
                    "error": f"结果合入被拒：{e}"}
        self._logRunEvent(run, "candidate_merged", {
            "candidate_id": candidate.candidateId,
            "revision": outcome.get("revision"),
            "approval": approvalNote,
        })
        self._notifyRoomCandidateSafe(run, "merged", candidate.candidateId,
                                      detail=f"revision={outcome.get('revision')}")
        self._recordExternalCandidateOutcome(run, survived=True)
        return {"merged": True, "revision": outcome.get("revision")}

    async def _approveMerge(self, run: SubAgentRun, candidate) -> tuple:
        """merge 动作纳入既有审批链（L0 自动放行留痕；env 可调 L1/L2）。

        M4（修复计划 2026-11-21）：审批通道故障一律 **fail-closed**——按未获准
        处理，候选保留在候选板（submitted）待人工处置（人可经房间候选卡或
        decide 工具在通道恢复后继续裁决）。原实现在通道故障时放行留痕，等于
        基础设施抖动豁免「需人审」语义（尤其 L2 强制人工）——已废弃。
        """
        import os as _os

        from neurova.agent.approval_chain import requestRunApproval

        raw = (_os.environ.get(MERGE_APPROVAL_LEVEL_ENV) or "").strip().upper()
        level = raw if raw in ("L0", "L1", "L2") else "L0"
        try:
            verdict = await requestRunApproval(
                run,
                action=f"merge_candidate:{candidate.candidateId}",
                reason=(f"合入子任务结果候选（run={run.subagent_id}，"
                        f"baseRevision={candidate.baseRevision}）"),
                level=level,
                context="swarm_candidate_merge",
            )
            if verdict.get("approved"):
                return True, f"approved:{verdict.get('level', level)}"
            return False, (verdict.get("pending_reason")
                           or verdict.get("status") or "not_approved")
        except Exception as e:  # noqa: BLE001 - 通道故障按未获准处理（fail-closed，候选保留）
            logger.warning("Swarm: merge 审批通道故障，按未获准处理（候选保留待人工）(%s): %s",
                           candidate.candidateId, e)
            return False, "approval_channel_unavailable"

    def applyRoomCandidateAction(self, candidateId: str, action: str, actor: str = "") -> Dict[str, Any]:
        """S9：人在房间对候选的直接处置（拦截=否决 / 采纳=CAS 合入）。

        判定权仍在候选板单源（CandidateMergeBoard），房间只是应答入口；
        采纳走 CAS 合入——冲突时候选保留、如实返回冲突（不静默覆盖）。
        """
        from neurova.agent.candidate_merge import CandidateConflictError, CandidateMergeError

        act = str(action or "").strip().lower()
        if act not in ("intercept", "merge"):
            return {"success": False, "error": "action 仅支持 intercept/merge"}
        candidate = self._candidates.candidate(candidateId)
        if candidate is None:
            return {"success": False, "error": f"候选不存在: {candidateId}"}
        run = self._runs.get(candidate.runId)
        if act == "intercept":
            rejected = self._candidates.rejectCandidate(
                candidateId, reason=f"房间拦截（by {actor or '群主'}）")
            if run is not None:
                self._logRunEvent(run, "candidate_rejected", {
                    "candidate_id": candidateId, "by": "room", "actor": str(actor or ""),
                })
                self._notifyRoomCandidateSafe(run, "rejected", candidateId,
                                              detail=f"房间拦截（by {actor or '群主'}）")
            return {"success": True, "action": "intercept",
                    "candidate_id": candidateId, "status": rejected.status}
        try:
            outcome = self._candidates.mergeCandidate(candidateId)
        except CandidateConflictError as e:
            if run is not None:
                self._notifyRoomCandidateSafe(run, "conflict", candidateId,
                                              detail=str(e)[:EVENT_ERROR_SUMMARY_CHARS])
            return {"success": False, "action": "merge", "conflict": True,
                    "candidate_id": candidateId, "error": str(e)}
        except CandidateMergeError as e:
            return {"success": False, "action": "merge",
                    "candidate_id": candidateId, "error": str(e)}
        if run is not None:
            self._logRunEvent(run, "candidate_merged", {
                "candidate_id": candidateId, "revision": outcome.get("revision"),
                "approval": f"room_action_by:{actor or '群主'}",
            })
            self._notifyRoomCandidateSafe(run, "merged", candidateId,
                                          detail=f"revision={outcome.get('revision')}")
        return {"success": True, "action": "merge", "candidate_id": candidateId,
                "revision": outcome.get("revision")}

    def candidateRecordsForRuns(self, runIds: List[str]) -> List[Dict[str, Any]]:
        """S12 档案读面：按 run 集合取候选记录（候选板单源读面，供读时 join）。

        只读不改；runIds 为空返回空表。返回 toDict 投影——content 是候选定稿
        正文引用，档案层按脱敏纪律截断展示，不搬运大正文。
        """
        wanted = {str(r or "").strip() for r in (runIds or []) if str(r or "").strip()}
        if not wanted:
            return []
        return [c.toDict() for c in self._candidates.allCandidates() if c.runId in wanted]
