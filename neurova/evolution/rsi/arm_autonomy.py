# -*- coding: utf-8 -*-
"""RSI 多臂自治与信号面（2026-12-15 从 orchestrator.py 拆出）。

为什么拆：`orchestrator.py` 在 12-07→12-13 一周内由 2723 行涨到 3498 行
（多臂协同 / SignalBus 发布 / 能力画像读面等批次），越过架构门禁硬限 3000
（`scripts/ci/architecture_check.py` 的 size-over-hard-cap）。按 AGENTS.md §5
「新装配逻辑落独立模块，不要回填」与 §1 R8，把这一簇**同一主题**的方法抽成
mixin，不改任何行为：

- SignalBus 发布面：`_signalBusInstance` / `_drainSignalBusInto` /
  `_publishHighSeverityToSignalBus` / `_publishErrorReflections`；
- 多臂候选与入账：`_armAutoState` / `autoApplyArms` / `_jointGateFilter`；
- 只读读面：`_weightedCandidatesReadout` / `_compositeGainReadout` /
  `_executorCapabilityReadout` / `_recordExecutorOutcome`；
- L3 调参：`_l3TuningProposal` / `_autoApplyL3Tuning`。

方法体逐字搬迁（含内部惰性 import），`RSIOrchestrator` 改为继承本 mixin；
`autoUpgradeImprover` 仍留在 orchestrator（它读模块级 `AUTO_UPGRADE_MIN_*`
常量，搬走会引入反向依赖）。

契约：本文件只承载上述方法，编排主流程仍以 `orchestrator.py` 为唯一入口。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

from .generation_ledger import GenerationStatus

logger = get_logger(__name__)


class RSIArmAutonomyMixin:
    """RSIOrchestrator 的多臂自治与信号面（要求宿主类提供同一批 self 状态）。"""

    def autoApplyArms(self) -> Dict[str, Any]:
        """相位门控的 eval 文本 / external 代码自动应用（无人干预闭环落地段）。

        判据分四层，任何一层不过都不动作：
        1. 总开关 ``auto_apply_skill_evolution_enabled()``（默认开）；
        2. 部署相位（phase 2 低风险 / 3 中风险 / 4 高风险，由控制器映射）；
        3. 证据硬门（文本评测 run / 非人工复核；代码 PR patch 风险映射）；
        4. P4-1 联合世代门禁：只有入了本轮主计划且世代未被拒的候选才落地。
        每轮有界（总数 ≤3、external ≤1），跨臂顺序由 ``sourceWeights`` 决定。

        失败的候选不吞：留在 PENDING 并把原因写进本轮读数；人工通道随时可用。
        """
        from neurova.evolution.rsi import policy_runtime
        from neurova.evolution.rsi.auto_apply_policy import (
            AUTO_APPLY_MAX_EXTERNAL_PER_ROUND,
            AUTO_APPLY_MAX_PER_ROUND,
            AUTO_APPROVER_PREFIX,
        )
        from neurova.evolution.rsi.source_scheduler import allocateSourceCandidates

        state = self._armAutoState()
        outcome: Dict[str, Any] = {
            "phase": state["phase"],
            "phase_raw": state["phase_raw"],
            "enabled": state["enabled"],
            "reason": state["reason"],
            "selected": [],
            "applied": [],
            "skipped": list(state["skipped"]),
        }
        if state["reason"]:
            self._last_auto_arms = outcome
            return outcome
        phase = int(state["phase"])
        if bool((getattr(self, "_last_debt_gate", {}) or {}).get("blocked")):
            outcome["reason"] = "debt_gate_blocked"
            self._last_auto_arms = outcome
            return outcome
        joint = self._jointGateFilter(state["eligible"])
        outcome["skipped"].extend(joint["skipped"])
        if joint["reason"]:
            outcome["reason"] = joint["reason"]
            self._last_auto_arms = outcome
            return outcome
        eligible = joint["eligible"]
        if not eligible:
            outcome["reason"] = "no_eligible_candidates"
            self._last_auto_arms = outcome
            return outcome

        plan = allocateSourceCandidates(
            eligible,
            policy_runtime.activeSourceWeights(),
            limit=AUTO_APPLY_MAX_PER_ROUND,
        )
        outcome["weights"] = plan["weights"]
        outcome["quota"] = plan["quota"]
        approver = f"{AUTO_APPROVER_PREFIX}:phase{phase}"
        service = None
        externalUsed = 0
        for candidate in plan["order"]:
            if (
                candidate.source == "external"
                and externalUsed >= AUTO_APPLY_MAX_EXTERNAL_PER_ROUND
            ):
                outcome["skipped"].append(
                    {
                        "source": candidate.source,
                        "candidate_id": candidate.candidateId,
                        "reason": "external_round_cap",
                    }
                )
                continue
            if candidate.source == "external":
                externalUsed += 1
            outcome["selected"].append(
                {
                    "source": candidate.source,
                    "candidate_id": candidate.candidateId,
                    "kind": candidate.kind,
                }
            )
            try:
                if candidate.source == "eval":
                    if service is None:
                        from neurova.evolution.eval.service import (
                            SkillEvolutionService,
                        )

                        service = SkillEvolutionService(self.agent_id)
                    ok = bool(
                        service.decide(
                            candidate.candidateId,
                            approve=True,
                            registry=None,
                            approver=approver,
                        )
                    )
                    error = "" if ok else "decide_failed"
                else:
                    result = self.self_improvement_proposer.approve_and_apply(
                        candidate.candidateId, approver=approver
                    )
                    ok = bool(getattr(result, "success", False))
                    error = "" if ok else str(
                        getattr(result, "error", "") or "apply_failed"
                    )
            except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其余候选
                ok = False
                error = str(exc)
            if ok:
                self._recordExecutorOutcome(candidate, survived=True)
                outcome["applied"].append(
                    {
                        "source": candidate.source,
                        "candidate_id": candidate.candidateId,
                        "kind": candidate.kind,
                        "approver": approver,
                    }
                )
                logger.info(
                    "RSI 自动应用 %s 臂候选 %s（phase=%s, approver=%s）",
                    candidate.source,
                    candidate.candidateId,
                    phase,
                    approver,
                )
            else:
                self._recordExecutorOutcome(candidate, survived=False)
                outcome["skipped"].append(
                    {
                        "source": candidate.source,
                        "candidate_id": candidate.candidateId,
                        "reason": error or "apply_failed",
                    }
                )
                logger.warning(
                    "RSI 自动应用未成 %s/%s（phase=%s）：%s",
                    candidate.source,
                    candidate.candidateId,
                    phase,
                    error or "apply_failed",
                )
        if outcome["applied"]:
            # P4-1：非参数臂应用落定（纯文本/代码世代在此记裁决/晋升；
            # 含参数变更的混合世代留给参数应用段统一开金丝雀窗）。
            plan = getattr(self, "_lastJointPlan", None)
            generationOrchestrator = getattr(self, "generationOrchestrator", None)
            if plan and generationOrchestrator is not None and hasattr(
                generationOrchestrator, "onArmApplyOutcome"
            ):
                try:
                    generationOrchestrator.onArmApplyOutcome(
                        roundNo=int(plan.get("round") or 0),
                        applied=list(outcome["applied"]),
                        failed=list(outcome["skipped"]),
                        approver=approver,
                    )
                except Exception as exc:  # noqa: BLE001 - 结算故障不改变应用结果
                    logger.warning("非参数臂世代结算失败（不改变应用结果）: %s", exc)
            # R6 实做次数：自动臂的真实应用也按当前相位记一笔（每轮至多一次）。
            self._phase_applied_counts[phase] = (
                self._phase_applied_counts.get(phase, 0) + 1
            )
        else:
            outcome["reason"] = "all_selected_failed"
            plan = getattr(self, "_lastJointPlan", None)
            generationOrchestrator = getattr(self, "generationOrchestrator", None)
            if plan and generationOrchestrator is not None and hasattr(
                generationOrchestrator, "onArmApplyOutcome"
            ):
                try:
                    generationOrchestrator.onArmApplyOutcome(
                        roundNo=int(plan.get("round") or 0),
                        applied=[],
                        failed=list(outcome["skipped"]),
                        approver=approver,
                    )
                except Exception as exc:  # noqa: BLE001 - 结算故障不改变应用结果
                    logger.warning("非参数臂世代结算失败（不改变应用结果）: %s", exc)
        self._last_auto_arms = outcome
        return outcome

    # ── P1-3：世代编排器挂接点（可选件，generationOrchestrator=None 时零行为变化）──

    def _armAutoState(self) -> Dict[str, Any]:
        """自动臂资格状态（开关 / 相位 / 证据门）——自动应用与世代打包共用。

        Returns:
            ``{phase, phase_raw, enabled, reason, eligible, skipped}``；
            reason 非空时 eligible 为空（不动作），原因可归因。
        """
        from neurova.evolution.rsi.auto_apply_policy import (
            evalAutoEligibility,
            externalAutoEligibility,
        )
        from neurova.evolution.rsi.source_scheduler import collectSourceCandidates

        phaseRaw = self.deployment_controller.get_current_phase()
        state: Dict[str, Any] = {
            "phase": None,
            "phase_raw": str(phaseRaw),
            "enabled": False,
            "reason": "",
            "eligible": [],
            "skipped": [],
        }
        try:
            from neurova.evolution.evolution_settings import (
                auto_apply_skill_evolution_enabled,
            )

            enabled = auto_apply_skill_evolution_enabled()
        except Exception as exc:  # noqa: BLE001 - 开关不可读按关闭处理（保守）
            logger.warning("自动应用臂开关读取失败，按关闭处理: %s", exc)
            enabled = False
        state["enabled"] = enabled
        if not enabled:
            state["reason"] = "auto_apply_disabled"
            return state
        try:
            phase = int(phaseRaw)
        except (TypeError, ValueError):
            # 相位读不出来就不动作：拿 Mock/字符串去比阈值只会把迭代炸掉，
            # 而"没法判定相位"在语义上等于"不允许自动应用"。
            state["reason"] = "phase_unavailable"
            logger.warning("自动应用臂跳过：部署相位不可解析（%r）", phaseRaw)
            return state
        state["phase"] = phase
        if phase < 2:
            state["reason"] = "phase_below_autonomy"
            return state
        try:
            candidates = [
                candidate
                for candidate in collectSourceCandidates(self)
                if candidate.source in ("eval", "external")
            ]
        except Exception as exc:  # noqa: BLE001 - 收集故障不阻断迭代
            logger.warning("自动应用臂候选收集失败: %s", exc)
            state["reason"] = "collect_failed"
            return state
        for candidate in candidates:
            if candidate.source == "eval":
                ok, reason = evalAutoEligibility(candidate.payload)
            else:
                ok, reason = externalAutoEligibility(
                    {**candidate.payload, "kind": candidate.kind},
                    phase=phase,
                    canAutoExecute=self.deployment_controller.can_auto_execute,
                )
            if ok:
                state["eligible"].append(candidate)
            else:
                state["skipped"].append(
                    {
                        "source": candidate.source,
                        "candidate_id": candidate.candidateId,
                        "reason": reason,
                    }
                )
        if not state["eligible"]:
            state["reason"] = "no_eligible_candidates"
            return state
        # P4-2 前置：external 候选按执行体历史存活率排序（权重配额不变，
        # 只决定同源内的先后）；无画像的执行体取 0.5 中性分。
        try:
            from neurova.evolution.harnessn.capability import (
                get_shared_capability_ledger,
            )

            capability = get_shared_capability_ledger()
            evalEligible = [
                candidate
                for candidate in state["eligible"]
                if candidate.source == "eval"
            ]
            externalEligible = sorted(
                [
                    candidate
                    for candidate in state["eligible"]
                    if candidate.source == "external"
                ],
                key=lambda candidate: -capability.score(
                    candidate.payload.get("executor_id") or ""
                ),
            )
            state["eligible"] = evalEligible + externalEligible
        except Exception as exc:  # noqa: BLE001 - 画像读取失败不改变资格
            logger.debug("执行体能力画像读取失败（保持原顺序）: %s", exc)
        return state

    def _jointGateFilter(self, eligible: List[Any]) -> Dict[str, Any]:
        """P4-1 联合世代门禁：只有入了主计划且世代未拒的候选才允许自动应用。"""
        plan = getattr(self, "_lastJointPlan", None)
        if not plan:
            return {"eligible": list(eligible), "reason": "", "skipped": []}
        roundNo = int(plan.get("round") or 0)
        generationOrchestrator = getattr(self, "generationOrchestrator", None)
        gen = (
            generationOrchestrator.generationForRound(roundNo)
            if generationOrchestrator is not None and roundNo
            else None
        )
        skipped = []
        if gen is None:
            reason = "joint_generation_missing"
        elif str(gen.status) == GenerationStatus.REJECTED.value:
            reason = "joint_generation_rejected"
        else:
            reason = ""
            primary = set(plan.get("primaryCandidateIds") or [])
            deferred = set(plan.get("deferredCandidateIds") or [])
            kept = []
            for candidate in eligible:
                if candidate.candidateId in primary:
                    kept.append(candidate)
                    continue
                skipped.append(
                    {
                        "source": candidate.source,
                        "candidate_id": candidate.candidateId,
                        "reason": (
                            "deferred_by_conflict"
                            if candidate.candidateId in deferred
                            else "not_in_primary_plan"
                        ),
                    }
                )
            return {"eligible": kept, "reason": "", "skipped": skipped}
        skipped = [
            {
                "source": candidate.source,
                "candidate_id": candidate.candidateId,
                "reason": reason,
            }
            for candidate in eligible
        ]
        return {"eligible": [], "reason": reason, "skipped": skipped}

    def _autoApplyL3Tuning(self) -> Optional[Dict[str, Any]]:
        """P6-1：调用世代编排器的 phase≥4 自动调参入口（fail-soft）。"""
        generation = getattr(self, "generationOrchestrator", None)
        if generation is None or not hasattr(generation, "autoApplyL3Tuning"):
            return None
        try:
            outcome = generation.autoApplyL3Tuning()
            self._lastL3TuningApplied = outcome
            return outcome
        except Exception as exc:  # noqa: BLE001 - 调参失败不阻断迭代
            logger.warning("L3 自动调参失败（不阻断迭代）: %s", exc)
            return {"applied": False, "reason": str(exc)}

    def _l3TuningProposal(self) -> Optional[Dict[str, Any]]:
        """P6-1 第一片：canaryWindow 调参提议（世代管线缺席时 None）。"""
        generation = getattr(self, "generationOrchestrator", None)
        if generation is None or not hasattr(generation, "l3TuningProposal"):
            return None
        try:
            return generation.l3TuningProposal()
        except Exception as exc:  # noqa: BLE001 - 提议失败不阻断状态面
            logger.debug("L3 调参提议失败: %s", exc)
            return None

    def _publishErrorReflections(self) -> None:
        """S1：把 validated error 反思发布为即时信号（默认关）。"""
        bus = self._signalBusInstance()
        if bus is None:
            return
        growth = getattr(self, "growth_log_manager", None)
        if growth is None or not hasattr(growth, "read_logs"):
            return
        try:
            from neurova.cognitive_layers.meta_cognition_layer.growth_log import (
                ReflectionLogStatus,
                ReflectionType,
            )
            from neurova.evolution.harnessn.signal_bus import SignalEvent

            entries = growth.read_logs(
                type=ReflectionType.ERROR,
                status=ReflectionLogStatus.VALIDATED,
                limit=5,
            )
            for entry in entries or []:
                bus.publish(
                    SignalEvent(
                        kind="error_reflection",
                        severity="high",
                        dedupeKey=f"error_reflection:{entry.id}",
                        payload={
                            "system": "error_reflection",
                            "reflection_id": entry.id,
                            "title": str(entry.title or "")[:200],
                            "content": str(entry.content or "")[:300],
                        },
                    )
                )
        except Exception as exc:  # noqa: BLE001 - 信号读取失败不阻断迭代
            logger.debug("error 反思发布失败: %s", exc)

    def _publishHighSeverityToSignalBus(
        self, feedback_signals: Dict[str, Any]
    ) -> None:
        bus = self._signalBusInstance()
        if bus is None:
            return
        from neurova.evolution.harnessn.signals import (
            SEVERITY_HIGH,
            classifySignal,
        )
        from neurova.evolution.harnessn.signal_bus import SignalEvent

        for system, signals in (feedback_signals or {}).items():
            if not isinstance(signals, dict):
                continue
            classification = classifySignal(signals)
            if classification.get("severity") != SEVERITY_HIGH:
                continue
            bus.publish(
                SignalEvent(
                    kind="feedback_high",
                    severity="high",
                    dedupeKey=f"{system}:{classification.get('reason')}",
                    payload={"system": system, "signals": signals},
                )
            )

    def _drainSignalBusInto(self, feedback_signals: Dict[str, Any]) -> None:
        bus = self._signalBusInstance()
        if bus is None:
            return
        for event in bus.drain(limit=50):
            if event.kind in (
                "g2_regression_cluster",
                "error_reflection",
                "human_takeover",
            ):
                self._signalIncidents = (
                    self._signalIncidents + [{
                        "kind": event.kind,
                        "severity": event.severity,
                        "dedupe_key": event.dedupeKey,
                        "payload": dict(event.payload or {}),
                    }]
                )[-20:]
                continue
            system = str((event.payload or {}).get("system") or event.kind)
            signals = (event.payload or {}).get("signals")
            if isinstance(signals, dict):
                feedback_signals.setdefault(system, signals)

    def _signalBusInstance(self):
        try:
            from neurova.evolution.harnessn.signal_bus import (
                get_shared_signal_bus,
                signalBusEnabled,
            )

            return get_shared_signal_bus() if signalBusEnabled() else None
        except Exception as exc:  # noqa: BLE001 - 总线不可用不阻断迭代
            logger.debug("SignalBus 不可用: %s", exc)
            return None

    def _weightedCandidatesReadout(self) -> Optional[Dict[str, Any]]:
        """多源候选加权调度摘要（sourceWeights 的状态面读点）。

        世代管线未挂接时返回 None（与 canary 读面同款：没装配不等于没候选）。
        调度读取失败按 fail-soft 留 warning，不阻断状态面本身。
        """
        generation = getattr(self, "generationOrchestrator", None)
        if generation is None or not hasattr(
            generation, "weightedPendingCandidates"
        ):
            return None
        try:
            plan = generation.weightedPendingCandidates(limit=10)
        except Exception as exc:  # noqa: BLE001 - 状态读失败不阻断状态面
            logger.warning("多源候选加权调度读数失败: %s", exc)
            return None
        return {
            "weights": plan.get("weights", {}),
            "configured_weights": plan.get("configuredWeights"),
            "quota": plan.get("quota", {}),
            "available": plan.get("available", {}),
            "total_available": plan.get("totalAvailable", 0),
            "top": [
                {
                    "source": candidate.source,
                    "candidate_id": candidate.candidateId,
                    "kind": candidate.kind,
                }
                for candidate in plan.get("order", [])[:10]
            ],
        }

    def _compositeGainReadout(self) -> Optional[Dict[str, Any]]:
        """P6-3 六指标族复合增益（世代管线未挂接时 None）。"""
        generation = getattr(self, "generationOrchestrator", None)
        if generation is None:
            return None
        try:
            from neurova.evolution.harnessn.composite_gain import (
                compositeGainReadout,
            )

            return compositeGainReadout(
                generations=generation.generationLedger().listAll(),
                budget=generation.budgetReadout(),
                improverProbe=self._paired_probe.run(),
                coverage=self._coverageReadout(),
            )
        except Exception as exc:  # noqa: BLE001 - 复合读数失败不阻断状态面
            logger.debug("复合增益读数失败: %s", exc)
            return None

    def _executorCapabilityReadout(self) -> List[Dict[str, Any]]:
        """执行体能力画像读面（P4-2 前置；读取失败按空表，不阻断状态面）。"""
        try:
            from neurova.evolution.harnessn.capability import (
                get_shared_capability_ledger,
            )

            return get_shared_capability_ledger().readout(limit=10)
        except Exception as exc:  # noqa: BLE001 - 画像读失败不阻断状态面
            logger.debug("执行体能力画像读面失败: %s", exc)
            return []

    def _recordExecutorOutcome(self, candidate: Any, *, survived: bool) -> None:
        """P4-2：external 候选结局写执行体能力画像（只观测，不自动淘汰）。"""
        if getattr(candidate, "source", "") != "external":
            return
        executorId = str((candidate.payload or {}).get("executor_id") or "")
        if not executorId:
            return
        try:
            from neurova.evolution.harnessn.capability import (
                get_shared_capability_ledger,
            )

            get_shared_capability_ledger().recordOutcome(
                executorId, survived=bool(survived), source="external"
            )
        except Exception as exc:  # noqa: BLE001 - 画像写失败不改变应用结果
            logger.debug("执行体能力画像写入失败: %s", exc)
