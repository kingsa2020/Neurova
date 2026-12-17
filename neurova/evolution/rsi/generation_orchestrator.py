"""世代编排器（P1-3）—— 把 RSI 迭代接进「世代账本 + 门禁链 + 影子验证」。

设计出处：docs/04-plans/2026-11-21-recursive-self-evolution-plan.md
§2.0 总体纲要、§2.2 架构总图（GenerationOrchestrator 枢纽）、§2.3 世代模型、
§3.4 gate_chain / §3.5 shadow_verify 的接线、§6 P1 批 P1-3。

职责（§2.2）：一次 RSI 迭代 → 一个世代。围绕 RSIOrchestrator 的优化建议
产出（run_iteration 的 optimizations 与人工批准通道 applyApprovedOptimizations）
挂接世代生命周期::

    openGeneration(proposed，signals=反馈信号摘要，changes=候选→targetId，
                   basisCommit=git HEAD 短 hash)
      → 影子验证（ShadowVerify，逐候选隔离子进程；L1 参数走参数覆盖路径）
      → GateChain.run：G0 存活（影子判据）→ G1 契约（守卫子集，复用探针判据
        数据）→ G2 业务（eval_harness 决策档 A/B，复用 R1 测量机）→
        G3 回归（与父代基线例级 A/B 零退化）→ 落账 gated
      → G0/门禁不过 → markRejected（影子失败候选自动淘汰，总纲）
      → 裁决（按 TargetRegistry.gateLevel：approval 记审批人；auto 全绿自动放行）
      → 人工批准（applyApprovedOptimizations 挂接点）→ canary
      → 应用落地 → 开启金丝雀观测窗（P1-4：观测窗内参数已应用，受限发布）
      → 窗满无异常 → markDeployed（promotedAt 落定）
      → 窗内检查点命中 should_rollback / 健康越界 → 自动回滚（恢复 R1 参数
        快照 + markRolledBack(restoredTo=parentNo) + 留痕原因，无人工确认）
      → markRolledBack（部署后回滚留档）

金丝雀观测窗（P1-4，详案 §2.0/§3.9/§5 L4-L5/§8-4）：世代过门禁且裁决为晋升后
不立即 markDeployed——先进入 canary 态并记录窗口起点；窗长读
``resolveRsiCanaryWindowSeconds()``（默认 300s，测试可经构造参数注入小值/0）。
窗内由既有 ``rollback_manager.should_rollback`` 判据观测（每轮 RSI 迭代即一个
检查点，见 ``observeOpenCanaries``），另可注入健康读数回调消费
``rsi_canary_rollback_thresholds``（当前无生产错误率信号源，默认 None 不参与
判定——诚实预留，不造假信号）。

phase 1 手动档语义不变：世代管线只做记录与验证，实际参数应用仍走 R1 的
人工批准端点；本件不改变应用触发条件——人工批准仍是应用的第一触发，
世代门禁只对「已接管线且门禁未通过」的轮次加一道诚实拒绝（409），
无世代档案时零行为变化（向后兼容）。

失败诚实（fail-soft）：影子验证/门禁任何异常不阻断 RSI 迭代本身，也不影响
生产 chat 链路——开代失败留 ``lastPipelineError`` 告警；影子执行崩溃的候选
按 failed 判据入账（fail-closed，不冒充通过）；被拒世代 markRejected 留档。
"""

from __future__ import annotations

import copy
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger
from neurova.evolution.rsi.gate_chain import (
    GATE_BUSINESS,
    GATE_CONTRACT,
    GATE_DOCTRINE,
    GATE_OVERALL,
    GATE_REGRESSION,
    GATE_SURVIVAL,
    GateChain,
    aggregateGateState,
)
from neurova.evolution.rsi.gate_verdict import (
    STATE_FAILED,
    STATE_PASSED,
    STATE_UNEVIDENCED,
    GateVerdict,
)
from neurova.evolution.rsi.generation_ledger import (
    ChangeRef,
    DecisionRef,
    DeploymentRef,
    EvolutionGeneration,
    GenerationLedger,
    GenerationStatus,
    GenerationTransitionError,
    SignalRef,
    normalizePolicyContext,
)
from neurova.evolution.rsi.candidate_policy import HISTORY_EVIDENCE_VERSIONS
from neurova.evolution.rsi.orchestrator import RSIManualApplyError
from neurova.evolution.rsi.shadow_verify import (
    KIND_PARAMETER,
    KIND_PATCH,
    ShadowChange,
    ShadowRunResult,
    ShadowVerify,
    aggregateOverall,
)
from neurova.evolution.harnessn.planner import (
    DEFAULT_MAX_PER_GENERATION,
    ArmChange,
    planMultiArmGenerations,
)
from neurova.evolution.rsi.source_scheduler import (
    SourceCandidate,
    allocateSourceCandidates,
)
from neurova.evolution.rsi.survival_probe import CRITERION_GUARD, CRITERION_ORDER
from neurova.evolution.rsi.target_registry import (
    EvolutionTargetRegistry,
    get_target_registry,
)

logger = get_logger(__name__)

__all__ = ["GenerationOrchestrator", "gitHeadShort"]

#: 本进程启动时刻（wall clock）——孤儿影子根清扫的年龄判据基准：
#: 只回收 mtime 早于它的 neurovaShadow-* 目录（属上代进程的遗留）。
_PROCESS_STARTED_AT = time.time()

#: RSI 参数族候选的注册表 targetId（首批 approval 档，单一事实源在 target_registry）。
RSI_PARAMETER_FAMILY_TARGET = "rsi.parameterFamily"

#: 影子验证隔离数据根的目录名前缀（shadow_verify 的 tempfile.mkdtemp 约定）——
#: 用毕回收只认这个前缀，防止误删测试桩/其它目录。
_SHADOW_ROOT_PREFIX = "neurovaShadow-"

#: 影子结论里属于「应用判据」的键（随 G0 计：候选连应用都落不了即没资格参评）。
#: textApply 是 P4 文本臂的证据绑定判据；textBaseline 是应用前技能正文新鲜度
#: 判据（防旧基线提案覆盖已改正文）；textShadow 是 T1 文本隔离执行面的完成
#: 判据（无 golden/无候选正文时不追加——冻结证据路径仍有效，见 _textShadowVerdict）。
_APPLY_VERDICT_KEYS = (
    "parameterApply",
    "patchApply",
    "shadowRun",
    "textApply",
    "textBaseline",
    "textShadow",
)

#: 影子结论里业务/回归判据的键（businessCriteria 回调产出，G2/G3 数据源）。
_BUSINESS_VERDICT_KEY = "g2Business"
_REGRESSION_VERDICT_KEY = "g3Regression"

#: 金丝雀窗满晋升所需的实测证据键（EVO-03：空读数窗满不得晋升）。
#: `measure_state=measured` 是首选标记；显式读数键存在即视为本轮有观测信号。
_CANARY_EVIDENCE_KEYS = ("gain", "gain_ci", "e2e_gain", "case_regressions", "roi")


def gitHeadShort() -> str:
    """当前 git HEAD 短 hash（世代 basisCommit 的可复现冻结用）。

    取不到（非 git 环境/命令缺失）时如实落 ``unknown``，不编造哈希。
    """
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            head = proc.stdout.strip()
            if head:
                return head
    except Exception:  # noqa: BLE001 - 取不到就如实说 unknown，不阻断
        pass
    return "unknown"


def _applyOverridesToSnapshot(
    liveParams: Dict[str, Dict[str, Any]],
    overrides: Dict[str, Dict[str, Any]],
) -> Dict[str, Dict[str, Any]]:
    """把候选参数覆盖代入活值快照的**深拷贝**（system→{param:value}，与候选生成同形）。"""
    snapshot = copy.deepcopy(liveParams)
    for system, params in (overrides or {}).items():
        snapshot.setdefault(str(system), {}).update(dict(params or {}))
    return snapshot


def _aggregateGateVerdict(gateKey: str, verdicts: List[GateVerdict]) -> GateVerdict:
    """一道门禁的判据集聚合为单条三态结论（聚合单源 ``aggregateGateState``，
    世代账本的 verdicts 映射每门只存一条）。"""
    state = aggregateGateState(verdicts)
    reasons = [v.reason for v in verdicts if v.reason]
    headline = "；".join(reasons[:4]) + ("…" if len(reasons) > 4 else "")
    return GateVerdict.of(
        state,
        f"{gateKey} 聚合 {len(verdicts)} 条判据为 {state}：{headline}",
        {"gate": gateKey, "count": len(verdicts), "states": [v.state for v in verdicts]},
    )


class GenerationOrchestrator:
    """世代编排器：提案 → 影子验证 → 门禁链 → 裁决 → 部署/拒绝（§2.2 枢纽）。

    挂接方式（最小侵入）：RSIOrchestrator 持有本件**可选引用**
    （``orchestrator.generationOrchestrator``，默认 None 时 RSI 行为零变化）；
    生产装配点在 ``agent_wiring.wireAgentRsi``。本件不重构 run_iteration 主体，
    挂接点：建议产出点（``onRoundProposals``）、人工批准通道
    （``gateManualApproval`` / ``onManualApprovalApplied``）、自动档应用落地
    （``onAutoApplyOutcome``）与每轮迭代的金丝雀观测驱动
    （``observeOpenCanaries``，P1-4）。
    """

    #: 策略来源回调（构造期注入）；类级缺省 None 让 __new__ 形态测试桩也有一致读法。
    _policyContextProvider: Optional[
        Callable[[], Optional[Dict[str, Any]]]
    ] = None

    def __init__(
        self,
        *,
        rsiOrchestrator: Optional[Any] = None,
        ledger: Optional[GenerationLedger] = None,
        registry: Optional[EvolutionTargetRegistry] = None,
        shadowVerify: Optional[Any] = None,
        canaryWindowSeconds: Optional[float] = None,
        canaryHealthCallback: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
        policyContextProvider: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
    ):
        """
        Args:
            rsiOrchestrator: RSI 编排器回引（G2/G3 判据取活值快照用；缺席时
                业务/回归判据如实落 unevidenced，不冒充通过）。
            ledger: 世代账本（缺省按 env ``NEUROVA_EVOLUTION_GENERATIONS`` 解析，
                未配置纯内存零 IO）。
            registry: 演化对象注册表（缺省取模块级单例）。
            shadowVerify: 影子验证执行器（缺省惰性构造，注入本件的业务判据回调）。
            canaryWindowSeconds: 金丝雀观测窗长（秒）的测试注入口；None＝读治理
                设置 ``resolveRsiCanaryWindowSeconds()``（决策时刻读取，默认 300s）。
                0＝窗即刻满足（批准应用后直接晋升）。
            canaryHealthCallback: 窗内健康读数回调（P1-4 阈值消费的可注入面）。
                返回 ``{"error_rate": x, "success_rate": y, "baseline_success_rate": z}``
                或 None；缺省 None＝阈值不参与判定（当前无生产错误率信号源，
                诚实预留，不造假信号）。
            policyContextProvider: 当前策略来源（provider/model）读取回调（生产装配
                由 agent 的 LLM 配置/客户端派生，每次开代现读以捕获模型切换）；
                缺省＝来源未知（空 dict，不编造）。
        """
        self._rsi = rsiOrchestrator
        self._ledger = ledger if ledger is not None else GenerationLedger()
        self._registry = registry if registry is not None else get_target_registry()
        self._shadowVerify = shadowVerify
        self._canaryWindowSeconds = canaryWindowSeconds
        self._canaryHealthCallback = canaryHealthCallback
        self._policyContextProvider = policyContextProvider
        self._lock = threading.RLock()
        self._roundGenerations: Dict[int, EvolutionGeneration] = {}
        self._roundChanges: Dict[int, List[ShadowChange]] = {}
        self._roundShadow: Dict[int, Dict[str, ShadowRunResult]] = {}
        # P4-1：本轮多臂打包计划读数（冲突拆分/被延后候选），读面出街用。
        self._roundJointPlans: Dict[int, Dict[str, Any]] = {}
        # P6-1 遥测：每代影子并发峰值（按 generationNo 索引）。
        self._shadowConcurrencyPeak: Dict[int, int] = {}
        # P6-1：影子排队/超时/失败计数（按 generationNo）。
        self._shadowRunTelemetry: Dict[int, Dict[str, int]] = {}
        # E1（2026-12-01）窄化重试门：本轮已完成过窄化重试的轮次集合
        # （每轮至多一次）。
        self._narrowRetryRounds: set = set()
        # P1-4：开着的金丝雀观测窗，按 RSI 轮次索引。
        # 值：{generationNo, startedMonotonic, startedAtIso, windowSeconds,
        #      snapshot(应用前参数快照，回滚恢复源), parentNo}
        self._canaryWindows: Dict[int, Dict[str, Any]] = {}
        self._evalHarness: Optional[Any] = None
        #: 最近一次管线故障的诚实留痕（开代失败不阻断迭代，但必须可见）。
        self.lastPipelineError: Optional[str] = None
        # P5-1 全局预算门：最近一次拒绝开代的读数（None=未被拦）。
        self._budgetBlock: Optional[Dict[str, Any]] = None

    # ── 读面 ──────────────────────────────────────────────────

    def generationForRound(self, roundNo: int) -> Optional[EvolutionGeneration]:
        """按 RSI 迭代轮次取世代档案（无则 None——查询面不抛）。"""
        with self._lock:
            return self._roundGenerations.get(int(roundNo))

    def generationLedger(self) -> GenerationLedger:
        """只读访问器：世代账本（P1-5 治理读面 GET /rsi/generations* 的数据源）。

        账本在本件构造时必装配（缺省按 env 解析，未配置纯内存零 IO），
        本访问器只暴露读取入口，不新增状态。
        """
        return self._ledger

    def currentPolicyContext(self) -> Dict[str, str]:
        """当前策略来源（provider/model）：开代点与治理读面共用的单一读取口。

        每次调用现读 provider 回调（模型/provider 可运行时切换，快照会过期）；
        未注入或读取失败⇒空 dict（来源未知，不编造）。
        """
        provider = self._policyContextProvider
        if provider is None:
            return {}
        try:
            return normalizePolicyContext(provider())
        except Exception as exc:  # noqa: BLE001 - 来源取不到按未知（不阻断开代）
            logger.debug("策略来源读取失败（按未知处理）: %s", exc)
            return {}

    # ── sourceWeights 完整多源：三臂待处理候选的加权调度（读面）──

    def pendingSourceCandidates(self) -> List[SourceCandidate]:
        """收集三臂待处理候选（收集实现单源在 ``source_scheduler``）。"""
        from neurova.evolution.rsi.source_scheduler import collectSourceCandidates

        return collectSourceCandidates(getattr(self, "_rsi", None))

    def weightedPendingCandidates(self, *, limit: int = 50) -> Dict[str, Any]:
        """三臂待处理候选的加权调度读面（sourceWeights 的真实消费点）。

        最新策略版本的 ``sourceWeights`` 决定跨臂顺序与配额；无策略版本时
        按现存源均分。返回只描述**选择结果**，不改变任何应用状态——
        eval/external 的人工审批红线由各自通道把守。
        """
        from neurova.evolution.rsi import policy_runtime

        configured = policy_runtime.activeSourceWeights()
        candidates = self.pendingSourceCandidates()
        result = allocateSourceCandidates(candidates, configured, limit=int(limit))
        available: Dict[str, int] = {}
        for candidate in candidates:
            available[candidate.source] = available.get(candidate.source, 0) + 1
        return {
            "configuredWeights": (
                dict(configured) if configured is not None else None
            ),
            "weights": result["weights"],
            "quota": result["quota"],
            "available": available,
            "totalAvailable": len(candidates),
            "order": result["order"],
        }

    # ── 元层调参（P3-2）：世代证据 → 策略候选 → 人工批准入账 ──

    def metaAdjustment(self):
        """按世代账本 + 当前策略台账算一份调参提议（只提议，不自动应用）。

        基线版本取共享策略台账的最新入账版本；空账从 ``P_0`` 起。该方法是
        治理读面 ``GET /rsi/policy/adjustment`` 的数据源——MetaEvaluator 由此
        成为生产消费方，不再只被测试引用（N-05 同类断点）。
        """
        from neurova.evolution.rsi.meta_evaluator import MetaEvaluator
        from neurova.evolution.rsi.policy import (
            EvolutionPolicy,
            get_shared_policy_ledger,
        )

        policyLedger = get_shared_policy_ledger()
        latest = policyLedger.latest()
        if latest is not None:
            policy = EvolutionPolicy.fromDict(latest["policy"])
            baseVersion = str(latest["version"])
        else:
            policy = EvolutionPolicy.default()
            baseVersion = "P_0"
        with self._lock:
            generations = self._ledger.listAll()
        return MetaEvaluator(baseVersion=baseVersion).evaluateAndPropose(
            policy=policy, generations=generations)

    def applyMetaAdjustment(self, *, approver: str) -> Dict[str, Any]:
        """人工批准元层调参：当前提议经批准后作为新策略版本入账。

        返回 ``{applied, baseVersion, newVersion, reason, summary,
        proposedPolicy}``；无候选/无人批准时 ``applied=False`` 并点名原因，
        不静默吞（调用方按 409 暴露）。
        """
        from neurova.evolution.rsi.meta_evaluator import MetaEvaluator
        from neurova.evolution.rsi.policy import get_shared_policy_ledger

        adjustment = self.metaAdjustment()
        policyLedger = get_shared_policy_ledger()
        applied = MetaEvaluator.applyIfApproved(
            adjustment, approver=approver, ledger=policyLedger)
        if applied:
            logger.info(
                "元层调参经人工批准入账: %s -> %s（审批人: %s）",
                adjustment.baseVersion, adjustment.newVersion, approver,
            )
        return {
            "applied": applied,
            "baseVersion": adjustment.baseVersion,
            "newVersion": adjustment.newVersion if applied else "",
            "reason": adjustment.reason,
            "summary": adjustment.summary,
            "unevidenced": adjustment.unevidenced,
            "proposedPolicy": (
                adjustment.proposedPolicy.toDict()
                if applied and adjustment.proposedPolicy is not None else None
            ),
        }

    def autoApplyMetaAdjustment(self) -> Dict[str, Any]:
        """相位解锁的免人工调参：仅 ``phase >= AUTO_APPLY_MIN_PHASE`` 才入账。

        与人工通道共用同一份提议算法与同一本策略台账；相位未达标/无候选时
        ``applied=False`` 并点名原因。自动入账摘要带「自动档 phase=N」，
        与人工批准在账本上可区分。
        """
        from neurova.evolution.rsi.meta_evaluator import (
            AUTO_APPLY_MIN_PHASE,
            MetaEvaluator,
        )
        from neurova.evolution.rsi.policy import get_shared_policy_ledger

        rsi = getattr(self, "_rsi", None)
        controller = getattr(rsi, "deployment_controller", None) if rsi is not None else None
        if controller is None:
            return {"applied": False, "phase": 0, "reason": "部署控制器不可用"}
        phase = int(controller.get_current_phase())
        if phase < AUTO_APPLY_MIN_PHASE:
            return {
                "applied": False,
                "phase": phase,
                "reason": f"phase {phase} < AUTO_APPLY_MIN_PHASE={AUTO_APPLY_MIN_PHASE}",
            }
        adjustment = self.metaAdjustment()
        applied = MetaEvaluator.applyAutomatically(
            adjustment, ledger=get_shared_policy_ledger(), phase=phase)
        return {
            "applied": applied,
            "phase": phase,
            "baseVersion": adjustment.baseVersion,
            "newVersion": adjustment.newVersion if applied else "",
            "reason": (f"元层调参自动入账（phase={phase}）"
                       if applied else adjustment.reason),
        }

    # ── P6-1 第一片：canaryWindow 调参提议 → 策略版本账 ──

    def l3TuningProposal(self) -> Dict[str, Any]:
        """按账本回滚率生成 canaryWindow 调参提议（只读）。"""
        from neurova.evolution.harnessn.l3_tuning import (
            proposeBudgetTuning,
            proposeCanaryWindowTuning,
            proposeShadowConcurrencyTuning,
        )
        from neurova.evolution.rsi.policy import (
            EvolutionPolicy,
            get_shared_policy_ledger,
        )

        latest = get_shared_policy_ledger().latest()
        policy = (
            EvolutionPolicy.fromDict(latest["policy"])
            if latest is not None
            else EvolutionPolicy.default()
        )
        generations = self._ledger.listAll()
        proposal = proposeCanaryWindowTuning(policy, generations)
        proposal["budget"] = proposeBudgetTuning(policy, generations)
        proposal["shadowConcurrency"] = proposeShadowConcurrencyTuning(
            policy, generations
        )
        return proposal

    def applyL3Tuning(
        self, *, approved_by: str, field: str = "canaryWindow"
    ) -> Dict[str, Any]:
        """把 L3 提议作为新策略版本入账（人工批准通道，单字段）。"""
        if not str(approved_by or "").strip():
            raise ValueError("approved_by 必填——无人署名的 L3 调参不许入账")
        from neurova.evolution.rsi.policy import (
            EvolutionPolicy,
            get_shared_policy_ledger,
        )

        ledger = get_shared_policy_ledger()
        latest = ledger.latest()
        policy = (
            EvolutionPolicy.fromDict(latest["policy"])
            if latest is not None
            else EvolutionPolicy.default()
        )
        baseVersion = str(latest["version"]) if latest is not None else "P_0"
        proposal = self.l3TuningProposal()
        if field == "canaryWindow":
            item = proposal
        elif field == "shadowConcurrency":
            item = proposal.get("shadowConcurrency")
        else:
            item = next(
                (
                    candidate
                    for candidate in (proposal.get("budget") or [])
                    if candidate.get("field") == field
                ),
                None,
            )
        if item is None or item.get("state") != "proposed":
            raise ValueError(
                f"无 {field} 调参候选（state={(item or {}).get('state')}）："
                f"{(item or {}).get('reason')}"
            )
        proposed = int(item["proposed"])
        current = int(item.get("current") or 0)
        overrides = {
            "sourceWeights": policy.sourceWeights,
            "maxTokensPerGeneration": policy.maxTokensPerGeneration,
            "maxWallMs": policy.maxWallMs,
            "shadowConcurrency": policy.shadowConcurrency,
            "canaryWindow": policy.canaryWindow,
            "gateThresholds": policy.gateThresholds,
        }
        overrides[field] = proposed
        newPolicy = EvolutionPolicy(**overrides)
        suffix = {
            "canaryWindow": "c",
            "maxTokensPerGeneration": "t",
            "maxWallMs": "w",
            "shadowConcurrency": "s",
        }[field]
        version = f"{baseVersion}+l3{suffix}{proposed}"
        ledger.register(
            version,
            f"L3 {field} {current}->{proposed}（{approved_by}）",
            newPolicy,
        )
        result = {
            "applied": True,
            "baseVersion": baseVersion,
            "newVersion": version,
            "field": field,
            "current": current,
            "proposed": proposed,
            "approved_by": str(approved_by),
        }
        logger.info("L3 调参入账: %s -> %s（%s）", baseVersion, version, approved_by)
        return result

    def autoApplyL3Tuning(self) -> Dict[str, Any]:
        """phase≥4 自动入账 canaryWindow 调参（低相位/无候选均不动作）。"""
        phase = int(self._rsi.deployment_controller.get_current_phase()) if self._rsi is not None else 0
        outcome: Dict[str, Any] = {"applied": False, "phase": phase, "reason": ""}
        if phase < 4:
            outcome["reason"] = "phase_below_4"
            return outcome
        try:
            outcome.update(self.applyL3Tuning(approved_by=f"auto:rsi:phase{phase}"))
        except Exception as exc:  # noqa: BLE001 - 无候选/越界均不动作
            outcome["reason"] = str(exc)
        return outcome

    def _autoApplyMetaAfterTerminal(self) -> None:
        """世代终局后的自动调参触发点（fail-soft：失败不阻断结算）。"""
        try:
            result = self.autoApplyMetaAdjustment()
            if result.get("applied"):
                logger.info(
                    "世代终局触发元层调参自动入账: phase=%s %s -> %s",
                    result.get("phase"), result.get("baseVersion"),
                    result.get("newVersion"),
                )
        except Exception as exc:  # noqa: BLE001 - 元层调参失败不阻断世代结算
            logger.warning("元层自动调参失败（不阻断世代结算）: %s", exc)

    # ── 挂接点 1：run_iteration 建议产出点 ────────────────────

    def _budgetAllowsOpen(self) -> Tuple[bool, str]:
        """P5-1 全局预算门（并发开窗/当日 token/墙钟）；未配置=放行。"""
        try:
            from neurova.evolution.harnessn.budget import get_shared_budget_gate

            return get_shared_budget_gate().check(
                openCanaries=len(self._canaryWindows)
            )
        except Exception as exc:  # noqa: BLE001 - 预算门故障不阻断开代（fail-soft）
            logger.debug("演化预算门读取失败（放行）: %s", exc)
            return True, ""

    def _recordBudgetBlock(self, roundNo: int, reason: str) -> None:
        self._budgetBlock = {"blocked": True, "round": int(roundNo), "reason": reason}
        self.lastPipelineError = f"round {roundNo} budget: {reason}"
        try:
            from neurova.evolution.harnessn.budget import get_shared_budget_gate

            get_shared_budget_gate().recordBlock(reason)
        except Exception as exc:  # noqa: BLE001 - 计数失败不阻断拒绝
            logger.debug("预算拒绝计数失败: %s", exc)
        logger.warning("演化预算门拒绝开代（round=%s）：%s", roundNo, reason)

    def onRoundProposals(
        self,
        *,
        roundNo: int,
        feedbackSignals: Dict[str, Any],
        optimizations: List[Dict[str, Any]],
        convergenceStatus: str = "",
    ) -> Optional[EvolutionGeneration]:
        """一次 RSI 迭代 → 一个世代：开代 + 影子验证 + 门禁链落账。

        由 run_iteration 的建议产出点调用；本方法自身 fail-soft（任何异常
        记入 ``lastPipelineError`` 并返回 None），不阻断迭代主体。
        """
        if not optimizations:
            return None  # 空轮无候选，不开代（没有「改了什么」可记）
        allowed, budgetReason = self._budgetAllowsOpen()
        if not allowed:
            self._recordBudgetBlock(roundNo, budgetReason)
            return None
        try:
            # I_2：历史证据投影按轮刷新（账本随开代增长，构造期快照会过期；
            # 每代投影走 B1 过滤——隔离硬门在投影层，策略只消费给定投影）。
            self._refreshPolicyProblemHistory()
            with self._lock:
                return self._openAndShadow(
                    int(roundNo), feedbackSignals, optimizations, convergenceStatus
                )
        except Exception as exc:  # noqa: BLE001 - 管线故障不阻断迭代，但必须留痕
            self.lastPipelineError = (
                f"round {roundNo}: {type(exc).__name__}: {exc}"
            )
            logger.warning("世代管线开代失败（不阻断迭代）: %s", self.lastPipelineError)
            return None

    def onMultiArmProposals(
        self,
        *,
        roundNo: int,
        feedbackSignals: Dict[str, Any],
        optimizations: List[Dict[str, Any]],
        armCandidates: List[Dict[str, Any]],
        convergenceStatus: str = "",
    ) -> Optional[EvolutionGeneration]:
        """P4-1：一次 RSI 迭代 → 一个**多臂打包世代**（参数+文本+代码）。

        规划器做冲突检测/拆代；本方法只开首位计划（其余候选留 PENDING，
        读数进 ``jointPlanForRound``）。参数候选按唯一参数名全部进首位计划，
        保证调用侧应用段与世代变更集一致。

        文本臂没有子进程影子能力：用提案的冻结评测证据绑定为 G0/G2/G3
        判据（``_textEvidenceResult``）；参数/代码臂照旧走隔离子进程影子。
        代码臂目标必须是注册表 L2 白名单成员，否则该候选不入代（留 PENDING）。

        本方法 fail-soft（与 ``onRoundProposals`` 同款），异常记
        ``lastPipelineError`` 并返回 None。
        """
        if not optimizations and not armCandidates:
            return None
        allowed, budgetReason = self._budgetAllowsOpen()
        if not allowed:
            self._recordBudgetBlock(roundNo, budgetReason)
            return None
        try:
            self._refreshPolicyProblemHistory()
            built: List[ArmChange] = []
            skipped: List[Dict[str, str]] = []
            for index, optimization in enumerate(optimizations):
                built.append(
                    ArmChange(
                        candidateId=f"opt-r{int(roundNo)}-{index + 1}",
                        source="rsi",
                        kind="parameter",
                        targetKey=str(optimization.get("parameter") or ""),
                        payload=optimization,
                    )
                )
            for candidate in armCandidates or []:
                arm = self._armChangeFromCandidate(candidate)
                if arm is None:
                    skipped.append(
                        {
                            "candidate_id": str(candidate.get("candidateId") or ""),
                            "reason": "unsupported_or_unregistered_target",
                        }
                    )
                    continue
                built.append(arm)
            plans = planMultiArmGenerations(
                built,
                maxPerGeneration=max(DEFAULT_MAX_PER_GENERATION, len(built)),
            )
            if not plans:
                return None
            primary = plans[0]
            parameterIds = {
                change.candidateId for change in primary.changes
                if change.kind == "parameter"
            }
            if len(parameterIds) != len(optimizations):
                # 参数名重复等异常形态：退回纯参数代，绝不带着未验证参数开代。
                logger.warning(
                    "多臂规划参数集不完整（%s/%s），退回纯参数世代",
                    len(parameterIds),
                    len(optimizations),
                )
                plans = [planMultiArmGenerations(built[: len(optimizations)])[0]]
                primary = plans[0]
                skipped.extend(
                    {"candidate_id": change.candidateId, "reason": "parameter_plan_conflict"}
                    for change in built[len(optimizations):]
                )
            deferred = [
                change.candidateId for plan in plans[1:] for change in plan.changes
            ]
            jointPlan = {
                "round": int(roundNo),
                "planCount": len(plans),
                "arms": list(primary.arms),
                "primaryCandidateIds": [
                    change.candidateId for change in primary.changes
                    if change.kind != "parameter"
                ],
                "deferredCandidateIds": deferred,
                "skippedCandidateIds": [item["candidate_id"] for item in skipped],
                "skipped": skipped,
                "conflicts": [
                    list(item) for plan in plans[1:] for item in plan.conflicts
                ],
            }
            self._roundJointPlans[int(roundNo)] = jointPlan
            with self._lock:
                return self._openAndShadow(
                    int(roundNo),
                    feedbackSignals,
                    optimizations,
                    convergenceStatus,
                    armCandidates=[
                        change for change in primary.changes
                        if change.kind != "parameter"
                    ],
                    jointPlan=jointPlan,
                )
        except Exception as exc:  # noqa: BLE001 - 管线故障不阻断迭代，但必须留痕
            self.lastPipelineError = (
                f"round {roundNo} multi-arm: {type(exc).__name__}: {exc}"
            )
            logger.warning("多臂世代管线开代失败（不阻断迭代）: %s", self.lastPipelineError)
            return None

    def jointPlanForRound(self, roundNo: int) -> Optional[Dict[str, Any]]:
        """本轮多臂打包读数（计划数/臂组合/延后候选/冲突），无则 None。"""
        with self._lock:
            plan = self._roundJointPlans.get(int(roundNo))
            return dict(plan) if plan is not None else None

    def budgetReadout(self) -> Dict[str, Any]:
        """P5-1 全局预算读面（日用量/上限/最近一次开代拒绝）。"""
        try:
            from neurova.evolution.harnessn.budget import get_shared_budget_gate

            readout = get_shared_budget_gate().readout()
        except Exception as exc:  # noqa: BLE001 - 读失败按未配置，不阻断状态面
            logger.debug("演化预算读面失败: %s", exc)
            readout = {"configured": False}
        readout["last_block"] = (
            dict(self._budgetBlock) if self._budgetBlock is not None else None
        )
        return readout

    def _armChangeFromCandidate(
        self, candidate: Dict[str, Any]
    ) -> Optional[ArmChange]:
        """臂候选 → 规划器输入；目标不可验证/不可演化时返回 None（留 PENDING）。"""
        candidateId = str((candidate or {}).get("candidateId") or "")
        kind = str((candidate or {}).get("kind") or "")
        if not candidateId or kind not in ("text", "patch"):
            return None
        if kind == "text":
            skillId = str((candidate or {}).get("skillId") or "")
            if not skillId:
                return None
            return ArmChange(
                candidateId=candidateId,
                source=str(candidate.get("source") or "eval"),
                kind="text",
                targetKey=f"skill:{skillId}",
                payload=dict(candidate),
            )
        targetFile = str((candidate or {}).get("targetFile") or "").replace("\\", "/")
        if not targetFile or self._targetIdForLocator(targetFile) is None:
            return None
        return ArmChange(
            candidateId=candidateId,
            source=str(candidate.get("source") or "external"),
            kind="patch",
            targetKey=f"file:{targetFile}",
            payload=dict(candidate),
        )

    def _targetIdForLocator(self, targetFile: str) -> Optional[str]:
        """项目文件 → 注册表 L2 targetId；不在 L2 白名单返回 None。"""
        try:
            for target in self._registry.listByLayer("L2"):
                locator = str(target.locator or "").split(":", 1)[0].replace("\\", "/")
                if locator == targetFile:
                    return str(target.targetId)
        except Exception as exc:  # noqa: BLE001 - 注册表不可读按未登记处理
            logger.warning("L2 注册表读取失败（patch 目标无法登记）: %s", exc)
        return None

    def _openAndShadow(
        self,
        roundNo: int,
        feedbackSignals: Dict[str, Any],
        optimizations: List[Dict[str, Any]],
        convergenceStatus: str,
        *,
        armCandidates: Optional[List[ArmChange]] = None,
        jointPlan: Optional[Dict[str, Any]] = None,
    ) -> EvolutionGeneration:
        self._budgetBlock = None
        signals = self._summarizeSignals(feedbackSignals, convergenceStatus)
        if jointPlan:
            signals.append(
                SignalRef(
                    kind="armBundle",
                    ref=f"round-{int(roundNo)}",
                    summary=(
                        f"arms={','.join(jointPlan.get('arms') or [])}; "
                        f"deferred={len(jointPlan.get('deferredCandidateIds') or [])}; "
                        f"conflicts={len(jointPlan.get('conflicts') or [])}"
                    ),
                )
            )
        changes = [self._changeRefFor(opt) for opt in optimizations]
        # 策略预算观测起点：墙钟 + 父进程 usage 快照（影子子进程用量不进父账，
        # 因此 token 只覆盖父进程内评测/LLM 真实消耗；无快照按 0 记）。
        budgetStarted = time.monotonic()
        budgetTokensBefore = self._usageTotalTokens()
        shadowChanges = [
            self._shadowChangeFor(opt, roundNo, index)
            for index, opt in enumerate(optimizations)
        ]
        textChanges: List[tuple] = []
        for arm in armCandidates or []:
            changeId = f"gen-r{int(roundNo)}-{len(changes) + 1}"
            changes.append(self._armChangeRefFor(arm))
            shadowChange = self._shadowChangeForArm(arm, changeId)
            if shadowChange is not None:
                shadowChanges.append(shadowChange)
            else:
                textChanges.append((changeId, arm))
        gen = self._ledger.openGeneration(
            parentNo=self._parentNo(),
            signals=signals,
            changes=changes,
            basisCommit=gitHeadShort(),
            roundNo=int(roundNo),
            ownerAgentId=self._ownerAgentId(),
            policyContext=self.currentPolicyContext(),
        )
        self._roundGenerations[roundNo] = gen
        self._roundChanges[roundNo] = shadowChanges

        # 联合验证：参数/代码走隔离子进程影子；文本臂用冻结评测证据绑定
        # （无子进程影子能力，见 _textEvidenceResult 的诚实声明）。
        shadowByChange: Dict[str, ShadowRunResult] = {}
        survivalVerdicts: List[GateVerdict] = []
        contractVerdicts: List[GateVerdict] = []
        businessVerdicts: List[GateVerdict] = []
        regressionVerdicts: List[GateVerdict] = []
        results: List[tuple] = []
        if shadowChanges:
            results.extend(
                zip(
                    [change.changeId for change in shadowChanges],
                    self._verifyChanges(gen, shadowChanges),
                )
            )
        for changeId, arm in textChanges:
            results.append((changeId, self._textEvidenceResult(changeId, arm)))
        for changeId, result in results:
            shadowByChange[changeId] = result
            for name, verdict in result.verdicts.items():
                if name == CRITERION_GUARD:
                    # 守卫子集归 G1 契约门（复用 survival_probe 的守卫判据数据）
                    contractVerdicts.append(verdict)
                elif name == _BUSINESS_VERDICT_KEY:
                    businessVerdicts.append(verdict)
                elif name == _REGRESSION_VERDICT_KEY:
                    regressionVerdicts.append(verdict)
                elif name in CRITERION_ORDER or name in _APPLY_VERDICT_KEYS:
                    survivalVerdicts.append(verdict)
        self._roundShadow[roundNo] = shadowByChange

        # 门禁链（§3.4）：G0 存活 → G1 契约 → G2 业务 → G3 回归
        # （G4 教义门仅 L2 代码态，L1 缺席不出键）。
        chain = GateChain().run(
            survivalVerdicts=survivalVerdicts,
            contractVerdicts=contractVerdicts or None,
            businessVerdicts=businessVerdicts or None,
            regressionVerdicts=regressionVerdicts or None,
        )
        overall = (
            chain.get(GATE_OVERALL)
            or [GateVerdict.unevidenced("门禁链未产出 overall 结论")]
        )[0]
        # E1 窄化重试门（默认关）：G2 业务/G3 回归失败且开关开 → 参数族候选
        # 窄化一次重走全量影子验证+门禁链；过门以窄化值落账，再败原样拒绝。
        # G0 存活失败不重试（结构问题不是幅度问题）。
        # 判据落账口径：触发重试时首轮按 .preNarrow 后缀走 recordVerdicts
        # （proposed→gated），次轮经注记形态直写 gen.verdicts（gated 态不可
        # 再走状态转移，annotateAttemptOutcome 同款先例）；未触发重试时
        # 首轮按原键落账（单轮形态行为与旧版逐值一致）。
        retriedChain = None
        if not overall and not armCandidates:
            # 窄化代数只作用于参数族；多臂打包世代不做窄化（文本/代码无同款
            # 幅度概念，混着重试会把未验证候选带进重试轮）。
            retriedChain = self._openAndShadowNarrowRetry(
                gen, roundNo, shadowChanges, optimizations, chain, overall
            )
            if retriedChain is not None:
                overall = (
                    retriedChain.get(GATE_OVERALL)
                    or [GateVerdict.unevidenced("窄化重试后门禁链未产出结论")])[0]
        if retriedChain is None:
            # 未触发重试：首轮判据原键落账（单轮形态行为与旧版逐值一致）
            self._recordChainVerdicts(gen, chain)
        # 重试已执行：判据已在 _openAndShadowNarrowRetry 内走完全部状态转移
        # （proposed→shadowTesting→gated），调用方不再重复落账。
        # 策略预算（P3-2 运行时消费）：存在策略版本时，单代墙钟/token 超限即拒绝。
        if overall:
            try:
                from neurova.evolution.rsi.policy_runtime import (
                    activeGenerationBudget,
                    budgetViolation,
                )

                budget = activeGenerationBudget()
                if budget is not None:
                    elapsedMs = (time.monotonic() - budgetStarted) * 1000.0
                    tokenDelta = max(
                        0, self._usageTotalTokens() - budgetTokensBefore
                    )
                    violation = budgetViolation(
                        budget, elapsedMs=elapsedMs, tokenDelta=tokenDelta
                    )
                    if violation:
                        overall = GateVerdict.failed(
                            violation,
                            evidence={
                                "gate": "budget",
                                "elapsedMs": round(elapsedMs, 3),
                                "tokenDelta": tokenDelta,
                                **{"maxTokens": budget[0], "maxWallMs": budget[1]},
                            },
                        )
                        logger.warning(
                            "世代 %s 超出策略预算：%s", gen.generationNo, violation
                        )
            except Exception as exc:  # noqa: BLE001 - 预算读取失败不阻断门禁结论
                logger.debug("策略预算判据读取失败（沿用门禁结论）: %s", exc)
        if not overall:
            # 门禁不过 → 世代自动拒绝（总纲：跑不通不落基线），留档可归因；
            # 影子失败在此短路（G0 failed 时 chain 只有 g0/overall）。
            # 留痕明细：拒绝是重要事实，必须点名哪条判据、什么状态/原因，
            # 否则在日志里只剩"被门禁拦下"，无法区分环境故障与真实失败。
            failedDetails = [
                "%s=%s:%s" % (gateName, verdict.state, str(verdict.reason or "")[:160])
                for gateName, verdicts in chain.items()
                for verdict in verdicts
                if verdict.state != STATE_PASSED
            ]
            logger.warning(
                "世代 %s 门禁拒绝（overall=%s）：%s",
                gen.generationNo, overall.state,
                " | ".join(failedDetails[:8]) or overall.reason,
            )
            self._ledger.markRejected(gen.generationNo, overall.reason)
        elif self._decisionKindFor(roundNo) == "auto":
            # auto 档（当前注册表首批无）：门禁全绿即自动放行进入金丝雀——
            # P1-4 起晋升不再在开代时落定：参数应用落地后开启观测窗
            # （onAutoApplyOutcome），窗满无异常才 markDeployed。
            self._ledger.recordDecision(gen.generationNo, DecisionRef(kind="auto"))
        self._cleanupShadowRoots(roundNo)
        # P6-1/P6-3 前置：每代遥测入账（wall/token/影子并发峰值）。
        try:
            self._ledger.recordGenerationTelemetry(
                gen.generationNo,
                {
                    "wallMs": int((time.monotonic() - budgetStarted) * 1000.0),
                    "tokenDelta": max(
                        0, self._usageTotalTokens() - budgetTokensBefore
                    ),
                    "shadowConcurrencyPeak": int(
                        self._shadowConcurrencyPeak.get(gen.generationNo, 1)
                    ),
                    **self._shadowRunTelemetry.get(gen.generationNo, {}),
                },
            )
        except Exception as exc:  # noqa: BLE001 - 遥测失败不阻断开代结束
            logger.debug("世代遥测入账失败: %s", exc)
        # P5-1 全局预算记账：本代实际 token/墙钟（预算门关闭时也记，读面有真实用量）。
        try:
            from neurova.evolution.harnessn.budget import get_shared_budget_gate

            get_shared_budget_gate().recordGeneration(
                tokens=max(0, self._usageTotalTokens() - budgetTokensBefore),
                wallMs=int((time.monotonic() - budgetStarted) * 1000.0),
            )
        except Exception as exc:  # noqa: BLE001 - 记账故障不阻断开代结束
            logger.debug("演化预算记账失败: %s", exc)
        return self._ledger.get(gen.generationNo)

    @staticmethod
    def narrowCandidateValue(current: Any, new: Any) -> Optional[float]:
        """E1 窄化代数：new = current + (new−current)/2（向现值退半步）。

        仅参数族适用；非数值诚实 None（不猜）。整数候选由调用方按需取整
        （本函数保真浮点，取整在 shadowChange 构造侧）。
        """
        try:
            c = float(current)
            n = float(new)
        except (TypeError, ValueError):
            return None
        return c + (n - c) / 2.0

    def _openAndShadowNarrowRetry(self, gen: EvolutionGeneration,
                                  roundNo: int, shadowChanges: List[ShadowChange],
                                  optimizations: List[Dict[str, Any]],
                                  firstChain: Dict[str, List[GateVerdict]],
                                  preOverall) -> Optional[Dict[str, List[GateVerdict]]]:
        """E1 窄化重试（每轮至多一次；G0 存活失败不重试——结构问题不是幅度问题）。

        返回第二轮门禁链结论（None = 不适用重试/再败按原样拒绝）。首轮判据
        键加后缀 .preNarrow 落账留档（两轮判据都留账，可归因）。
        """
        from neurova.evolution.evolution_settings import load_settings

        if not getattr(load_settings(), "rsi_narrow_retry_enabled", False):
            return None
        if roundNo in self._narrowRetryRounds:
            return None  # 每轮至多一次
        # changeId → optimizations/gen.changes 下标（同轮同序一一对应）；
        # 窄化注记必须按 changeId 精确落项，不能靠参数名前缀（s.a 会撞 s.a.b）。
        shadowIndexById = {
            str(change.changeId): index for index, change in enumerate(shadowChanges)
        }
        # G0 存活失败不重试
        g0 = (firstChain.get(GATE_SURVIVAL) or [])
        if g0 and g0[0].state == GateVerdict.STATE_FAILED:
            return None
        # 只有 G2 业务 / G3 回归失败才值得窄化（幅度问题）
        business = firstChain.get(GATE_BUSINESS) or []
        regression = firstChain.get(GATE_REGRESSION) or []
        if (not business or business[0].state != GateVerdict.STATE_FAILED) and (
                not regression or regression[0].state != GateVerdict.STATE_FAILED):
            return None
        # 参数族检查：全轮 shadowChange 均为参数族才窄化
        if any(c.kind != "parameter" for c in shadowChanges):
            return None
        narrowedChanges = []
        for change, opt in zip(shadowChanges, optimizations):
            if change.kind != "parameter" or not change.parameterOverrides:
                narrowedChanges.append(change)
                continue
            overrides = copy.deepcopy(change.parameterOverrides)
            current = opt.get("current_value")
            for system, params in overrides.items():
                for paramName, value in params.items():
                    narrowedValue = self.narrowCandidateValue(current, value)
                    if narrowedValue is not None:
                        params[paramName] = narrowedValue
            narrowedChanges.append(replace(change, parameterOverrides=overrides))
        # 首轮判据键加后缀走 recordVerdicts（proposed→shadowTesting）——
        # 两轮判据都留账，可归因。
        preChain: Dict[str, GateVerdict] = {}
        for gateKey, verdicts in firstChain.items():
            if verdicts:
                preChain[f"{gateKey}.preNarrow"] = verdicts[0]
        self._ledger.recordVerdicts(gen.generationNo, preChain)
        # 第二轮全量影子验证 + 门禁链
        shadowByChange: Dict[str, ShadowRunResult] = {}
        survival, contract, businessV, regressionV = [], [], [], []
        for change in narrowedChanges:
            result = self._verifyChange(gen, change)
            shadowByChange[change.changeId] = result
            for name, verdict in result.verdicts.items():
                if name == CRITERION_GUARD:
                    contract.append(verdict)
                elif name == _BUSINESS_VERDICT_KEY:
                    businessV.append(verdict)
                elif name == _REGRESSION_VERDICT_KEY:
                    regressionV.append(verdict)
                elif name in CRITERION_ORDER or name in _APPLY_VERDICT_KEYS:
                    survival.append(verdict)
        self._roundShadow[roundNo] = shadowByChange
        secondChain = GateChain().run(
            survivalVerdicts=survival,
            contractVerdicts=contract or None,
            businessVerdicts=businessV or None,
            regressionVerdicts=regressionV or None,
        )
        overall = (secondChain.get(GATE_OVERALL)
                   or [GateVerdict.unevidenced("门禁链未产出 overall 结论")])[0]
        # 次轮判据原键走 recordVerdicts（shadowTesting→gated）
        secondChainFlat: Dict[str, GateVerdict] = {}
        for gateKey in (GATE_SURVIVAL, GATE_CONTRACT, GATE_BUSINESS,
                        GATE_REGRESSION, GATE_DOCTRINE, GATE_OVERALL):
            verdicts = secondChain.get(gateKey) or []
            if verdicts:
                secondChainFlat[str(gateKey)] = verdicts[0]
        if secondChainFlat:
            self._ledger.recordVerdicts(gen.generationNo, secondChainFlat)
        if overall and overall.state == GateVerdict.STATE_PASSED:
            # 窄化过门：把窄化值回写应用源 optimizations（后续 apply 与人工批准
            # 都读这一份）并落 gen.changes 注记；按 changeId 精确匹配账本项。
            for change, opt in zip(narrowedChanges, optimizations):
                if change.kind != "parameter" or not isinstance(opt, dict):
                    continue
                originalNew = opt.get("new_value")
                index = shadowIndexById.get(str(change.changeId))
                if index is None or index >= len(gen.changes):
                    continue
                genChange = gen.changes[index]
                if genChange.kind != "parameter":
                    continue
                system = str(opt.get("system") or "")
                parameter = str(opt.get("parameter") or "")
                paramName = parameter.split(".", 1)[1] if "." in parameter else parameter
                narrowedOverrides = change.parameterOverrides or {}
                narrowedNew = (narrowedOverrides.get(system) or {}).get(paramName)
                if narrowedNew is None:
                    continue
                if (
                    isinstance(originalNew, int)
                    and not isinstance(originalNew, bool)
                    and isinstance(opt.get("current_value"), int)
                    and not isinstance(opt.get("current_value"), bool)
                ):
                    narrowedNew = int(round(float(narrowedNew)))
                opt["new_value"] = narrowedNew
                # frozen dataclass：replace 重建（不改原对象）
                gen.changes[index] = replace(
                    genChange,
                    ref=(
                        f"{genChange.ref}（窄化重试通过：原值 {originalNew} → "
                        f"窄化值 {narrowedNew}）"
                    ),
                )
            self._narrowRetryRounds.add(roundNo)
        # 返回语义：None = 未触发重试；dict = 重试已执行（过门或再败）
        # ——调用方按此决定两轮判据的落账口径。
        return secondChain

    def _verifyChanges(
        self, gen: EvolutionGeneration, changes: List[ShadowChange]
    ) -> List[ShadowRunResult]:
        """按策略并发度执行影子验证（并发度 1 = 串行现状）。

        `ShadowVerify` 无可变共享状态（各候选独立隔离根），可并发 verify；
        先预热单例再进线程池，避免多线程竞建。任何一个候选的异常仍由
        `_verifyChange` 翻译成 failed 判据，不炸整批。
        """
        concurrency = 1
        try:
            from neurova.evolution.rsi.policy_runtime import activeShadowConcurrency

            concurrency = max(1, int(activeShadowConcurrency()))
        except Exception as exc:  # noqa: BLE001 - 策略读取失败按串行
            logger.debug("影子并发度读取失败，按串行执行: %s", exc)
        effective = max(1, min(concurrency, len(changes)))
        self._shadowConcurrencyPeak[gen.generationNo] = effective
        if concurrency <= 1 or len(changes) <= 1:
            results = [self._verifyChange(gen, change) for change in changes]
        else:
            self._shadow()  # 预热单例（懒建在锁内，线程池内不再竞建）
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=effective) as pool:
                results = list(
                    pool.map(lambda change: self._verifyChange(gen, change), changes)
                )
        timeouts = 0
        failures = 0
        for result in results:
            if str(getattr(result, "overall", "")) == STATE_FAILED:
                failures += 1
            for verdict in (getattr(result, "verdicts", {}) or {}).values():
                reason = str(getattr(verdict, "reason", "") or "")
                if "影子验证子进程" in reason and "未完成" in reason:
                    timeouts += 1
        self._shadowRunTelemetry[gen.generationNo] = {
            "shadowQueueDepthPeak": max(0, len(changes) - effective),
            "shadowTimeoutCount": timeouts,
            "shadowFailureCount": failures,
        }
        return results

    def _verifyChange(self, gen: EvolutionGeneration, change: ShadowChange) -> ShadowRunResult:
        """单候选影子验证（隔离子进程）；执行崩溃 = 该候选没跑成，fail-closed 记 failed。"""
        try:
            return self._shadow().verify(change)
        except Exception as exc:  # noqa: BLE001 - 影子执行异常按 failed 判据入账
            self.lastPipelineError = (
                f"generation {gen.generationNo} shadow {change.changeId}: "
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "世代 %s 影子验证异常（changeId=%s）: %s",
                gen.generationNo, change.changeId, exc,
            )
            return ShadowRunResult(
                changeId=change.changeId,
                kind=change.kind,
                verdicts={
                    "shadowRun": GateVerdict.failed(
                        f"影子验证执行异常: {exc}",
                        evidence={"changeId": change.changeId},
                    )
                },
                overall=STATE_FAILED,
                durationMs=0,
                dataRoot="",
                workspace="",
            )

    # ── 挂接点 2：applyApprovedOptimizations 人工批准通道 ─────

    def gateManualApproval(
        self, *, roundNo: int, approvedBy: str
    ) -> Optional[EvolutionGeneration]:
        """人工批准前的世代门禁：门禁未通过的世代拒绝应用（参数不落地）。

        - 本轮无世代档案（开代失败/未挂接）→ **409 拒绝**（EVO-03：门禁缺证据
          不得放行；无档案＝未验证，不能以"管线故障"换取应用许可）；
        - 世代已被拒（影子失败/门禁未过）→ 409；
        - gated（门禁全绿待裁决）→ 记裁决（approval 档记审批人）→ canary；
        - canary（已裁决、上次应用中断的重试）→ 放行，不重复裁决。
        """
        gen = self.generationForRound(roundNo)
        if gen is None:
            raise RSIManualApplyError(
                "本轮无世代档案（开代失败或影子/门禁未验证），门禁无证据——"
                "拒绝批准应用；请先修复世代管线并重跑该轮",
                409,
            )
        if gen.status == GenerationStatus.REJECTED.value:
            reason = gen.decision.reason if gen.decision is not None else "门禁未通过"
            raise RSIManualApplyError(
                f"世代 {gen.generationNo} 已被门禁拒绝，参数不应用：{reason}", 409
            )
        if gen.status == GenerationStatus.CANARY.value:
            return gen
        if gen.status != GenerationStatus.GATED.value:
            raise RSIManualApplyError(
                f"世代 {gen.generationNo} 门禁未完成（status={gen.status}），暂不可批准应用",
                409,
            )
        self._ledger.recordDecision(gen.generationNo, self._decisionFor(roundNo, approvedBy))
        return self._ledger.get(gen.generationNo)

    def autoApplyAllowed(self, roundNo: int) -> bool:
        """自动档应用放行判定（P1-6 总纲：生产基线只接受全绿世代的晋升）。

        与人工通道 ``gateManualApproval`` 的 409 同一语义——自动档不是绕过
        门禁的后门：世代被门禁拒绝（影子失败/门禁未过）时其候选必须自动
        淘汰，参数不落地（§2.0「影子失败→候选自动淘汰，不落基线」）。

        - 本轮无世代档案（开代失败/未挂接）→ **False**（EVO-03：无证据不得自动
          落基线；调用方如实记 blocked_by_gate）；
        - 世代 rejected → False（调用方不得应用）；
        - 其余状态（gated/canary）→ 放行（应用段与观测窗语义照旧）。
        """
        gen = self.generationForRound(roundNo)
        if gen is None:
            return False
        return gen.status != GenerationStatus.REJECTED.value

    def onManualApprovalApplied(
        self, *, roundNo: int, approvedBy: str, outcome: Dict[str, Any]
    ) -> Optional[EvolutionGeneration]:
        """应用段落定后的部署挂接（P1-4）：应用落地 → 开金丝雀观测窗；
        回滚/未落地 → markRejected。晋升改由窗满检查点落定。"""
        return self._settlePostApply(
            roundNo, outcome, channel="人工批准",
            channelNote=f"approved_by={approvedBy}",
        )

    def onAutoApplyOutcome(
        self, *, roundNo: int, outcome: Dict[str, Any]
    ) -> Optional[EvolutionGeneration]:
        """自动档应用段落定后的部署挂接（P1-4）：与人工通道同一套观测窗语义。"""
        return self._settlePostApply(
            roundNo, outcome, channel="自动档", channelNote="",
            recordAutoDecision=True,
        )

    def _settlePostApply(
        self,
        roundNo: int,
        outcome: Dict[str, Any],
        *,
        channel: str,
        channelNote: str,
        recordAutoDecision: bool = False,
    ) -> Optional[EvolutionGeneration]:
        """应用段落定共通处理：落地 → 开观测窗；回滚/未落地 → 拒绝留档。

        金丝雀＝受限发布：观测窗内参数**已应用**（非影子重跑）。窗口起点在
        此刻记录；恢复源取 R1 应用段的应用前参数快照（``_lastPreApplySnapshot``，
        R1 在每次应用前自拍），不另造第二份快照。
        """
        gen = self.generationForRound(roundNo)
        if gen is None:
            return None
        # P6-3 前置：把本代实测增益与“是否量出”写进遥测（单位预算增益分子）。
        gain = outcome.get("gain")
        if isinstance(gain, (int, float)):
            try:
                self._ledger.recordGenerationTelemetry(
                    gen.generationNo,
                    {
                        "gain": float(gain),
                        "gainEvidenced": bool(outcome.get("gain_evidenced")),
                    },
                )
            except Exception as exc:  # noqa: BLE001 - 遥测失败不阻断结算
                logger.debug("世代增益遥测入账失败: %s", exc)
        # A2 实测回写：结算即对账——本轮实测读数（gain/rolled_back/可选逐任务
        # 前后分）注记回每条 change 的 observedOutcome。任何状态可注（对账
        # 完整性），先注记再落状态分支，两相不扰。
        self._annotateAttemptOutcomes(gen, outcome)
        if outcome.get("rollback_failed"):
            # EVO-02：应用段回滚执行失败（有害参数仍在线上）——世代不得按
            # "已回滚/已部署"记账，也不得在失败之上开观测窗，如实拒绝留档。
            self._settleReject(
                gen, f"{channel}应用段回滚执行失败（有害参数仍在线上），世代淘汰"
            )
        elif outcome.get("rolled_back"):
            self._settleReject(
                gen, f"{channel}应用段触发回滚判据，世代淘汰（未部署）"
            )
        elif int(outcome.get("applied_count") or 0) >= 1:
            # A17-01：自动通道（phase≥2 低风险自动应用）在应用落地后必须像
            # 人工批准通道一样先落裁决（GATED→CANARY），否则生产注册表全为
            # approval 档时 _openAndShadow 不会落裁决，世代永远停在 gated：
            # 不开观测窗、不晋升、越界也不自动回滚。自动通道的裁决类型明确
            # 记 auto（无人工审批人），与自动应用事实一致。
            if recordAutoDecision and gen.status == GenerationStatus.GATED.value:
                self._ledger.recordDecision(
                    gen.generationNo,
                    DecisionRef(
                        kind="auto",
                        reason=f"{channel}参数应用已落地，自动进入金丝雀观测",
                    ),
                )
                gen = self._ledger.get(gen.generationNo)
            if gen.status == GenerationStatus.CANARY.value:
                if int(roundNo) in self._canaryWindows:
                    return gen  # 应用中断重试：窗口已在观测，不重复开窗
                self._openCanaryWindow(int(roundNo), gen)
        elif gen.status == GenerationStatus.CANARY.value:
            self._settleReject(
                gen,
                f"{channel}后应用未落地（applied_count={outcome.get('applied_count')}）",
            )
        return self._ledger.get(gen.generationNo)

    def _settleReject(self, gen: EvolutionGeneration, reason: str) -> None:
        """结算改判（A2）：仅对未终局代落 rejected；已终局代保留原终局。

        合法性**单源**在账本转移表（``markRejected`` 只许从
        proposed/shadowTesting/gated/canary 发起）——此处不复制第二份状态表，
        已终局（rejected/rolledBack/deployed）的改判尝试被账本点名拒绝时如实
        留痕放行：先前终局保留，结算读数已先行经 ``_annotateAttemptOutcomes``
        注记（对账完整性不依赖改判）。
        """
        try:
            self._ledger.markRejected(gen.generationNo, reason)
        except GenerationTransitionError as exc:
            logger.info("结算改判跳过（世代已终局，保留原终局）: %s", exc)

    # ── P1-4：金丝雀观测窗与自动回滚 ──────────────────────────

    @staticmethod
    def _usageTotalTokens() -> int:
        """父进程 usage 快照总 token；不可得按 0（预算判据不伪造用量）。"""
        try:
            from neurova.core.usage_accounting import get_usage_accounting

            return int(get_usage_accounting().snapshot()["total"]["total_tokens"])
        except Exception:  # noqa: BLE001 - 记账缺席按 0
            return 0

    def _resolveCanaryWindowSeconds(self) -> float:
        """观测窗长：测试注入 > 策略版本覆盖 > 治理设置（活旋钮，不缓存）。"""
        if self._canaryWindowSeconds is not None:
            return float(self._canaryWindowSeconds)
        from neurova.evolution.rsi.policy_runtime import activeCanaryWindow

        policyWindow = activeCanaryWindow()
        if policyWindow is not None:
            return float(policyWindow)
        from neurova.security.governance_settings import resolveRsiCanaryWindowSeconds

        return float(resolveRsiCanaryWindowSeconds())

    def _openCanaryWindow(
        self, roundNo: int, gen: EvolutionGeneration
    ) -> None:
        """开启观测窗并记录起点（参数已应用）；窗长 0 视为即刻满足，直接晋升。"""
        windowSeconds = self._resolveCanaryWindowSeconds()
        startedAtIso = datetime.now(timezone.utc).isoformat()
        snapshot: Dict[str, Any] = {}
        if self._rsi is not None:
            snapshot = dict(getattr(self._rsi, "_lastPreApplySnapshot", None) or {})
        self._canaryWindows[int(roundNo)] = {
            "generationNo": gen.generationNo,
            "startedMonotonic": time.monotonic(),
            "startedAtIso": startedAtIso,
            "windowSeconds": float(windowSeconds),
            "snapshot": snapshot,
            "parentNo": gen.parentNo,
            # EVO-03：最近一次检查点的证据状态（pending/measured/insufficient）
            "lastEvidence": "pending",
        }
        try:
            # P0-③：窗长与应用前参数快照一并落盘——重启后观测窗据此重挂、
            # 自动回滚据此恢复安全态（快照不落盘＝重启后回不去）。
            self._ledger.annotateCanaryWindow(
                gen.generationNo,
                startedAtIso,
                windowSeconds=windowSeconds,
                snapshot=snapshot,
            )
        except Exception as exc:  # noqa: BLE001 - 注记失败不阻断观测，但必须留痕
            self.lastPipelineError = (
                f"generation {gen.generationNo} canary annotate: "
                f"{type(exc).__name__}: {exc}"
            )
            logger.warning(
                "世代 %s 观测窗起点落账失败（观测继续，但结算对账缺起点）: %s",
                gen.generationNo, exc,
            )
        logger.info(
            "世代 %s 金丝雀观测窗开启（round=%s 窗长=%.1fs 参数已应用）",
            gen.generationNo, roundNo, windowSeconds,
        )
        if windowSeconds <= 0:
            # 窗长 0：观测窗即刻满足（演练一）——无需等待检查点，直接晋升。
            self._promoteCanary(int(roundNo), self._canaryWindows[int(roundNo)], gen)

    def canaryCheckpoint(
        self, roundNo: int, readings: Optional[Dict[str, Any]] = None
    ) -> Optional[EvolutionGeneration]:
        """金丝雀观测检查点：窗内判据观测；越界自动回滚，窗满晋升。

        - 检查点命中 ``rollback_manager.should_rollback``（读数由调用方/迭代
          驱动注入）或健康阈值越界 → **全自动回滚**（恢复 R1 应用前参数快照
          + markRolledBack(restoredTo=parentNo) + 留痕原因，无人工确认，总纲）；
        - 窗满且无异常 → markDeployed（promotedAt 落定）；
        - 窗未满且判据未命中 → 保持 canary；
        - 该轮无开窗（未开代/已结算）→ 幂等返回当前世代档案。
        """
        with self._lock:
            return self._canaryCheckpointLocked(roundNo, readings)

    def _canaryCheckpointLocked(
        self, roundNo: int, readings: Optional[Dict[str, Any]]
    ) -> Optional[EvolutionGeneration]:
        window = self._canaryWindows.get(int(roundNo))
        if window is None:
            return self.generationForRound(roundNo)
        gen = self._ledger.get(window["generationNo"])
        if gen is None or gen.status != GenerationStatus.CANARY.value:
            # 窗口对应的世代已不在观测态（外部处置/重启后账本回放）：关窗防漏。
            self._canaryWindows.pop(int(roundNo), None)
            return gen
        reason = self._canaryRollbackReason(readings)
        if reason:
            return self._executeCanaryRollback(int(roundNo), window, gen, reason)
        elapsed = time.monotonic() - window["startedMonotonic"]
        if elapsed >= window["windowSeconds"]:
            if not self._canaryEvidenceSufficient(readings):
                # EVO-03：窗满但没有任何实测证据 ⇒ 不晋升（缺口如实留在观测面）。
                window["lastEvidence"] = "insufficient"
                logger.warning(
                    "世代 %s 金丝雀窗满但观测证据不足，保持 canary 不晋升"
                    "（readings=%r）",
                    gen.generationNo,
                    sorted((readings or {}).keys()),
                )
                return gen
            window["lastEvidence"] = "measured"
            return self._promoteCanary(int(roundNo), window, gen)
        return gen

    @staticmethod
    def _canaryEvidenceSufficient(readings: Optional[Dict[str, Any]]) -> bool:
        """窗满晋升的证据判据（单一出口）：无读数/空读数一票拒绝。"""
        if not isinstance(readings, dict) or not readings:
            return False
        if readings.get("measure_state") == "measured":
            return True
        return any(key in readings for key in _CANARY_EVIDENCE_KEYS)

    def observeOpenCanaries(
        self, readings: Optional[Dict[str, Any]] = None
    ) -> List[EvolutionGeneration]:
        """观测全部开窗世代（生产驱动：RSI 每轮迭代调用一次，fail-soft 由调用方兜）。

        ``readings`` 是本轮迭代的健康读数（gain/gain_ci/e2e_gain/
        case_regressions/convergence_status/roi），喂给每个开窗世代的
        should_rollback 判据——金丝雀窗内参数已应用，后续迭代的实测读数
        就是窗内观测信号。
        """
        settled: List[EvolutionGeneration] = []
        with self._lock:
            rounds = sorted(self._canaryWindows.keys())
        for roundNo in rounds:
            result = self.canaryCheckpoint(roundNo, readings)
            if result is not None:
                settled.append(result)
        return settled

    def canaryReadout(self) -> Dict[str, Any]:
        """开窗观测面（get_status 呈报用）：哪几代在观测、观测了多久。"""
        with self._lock:
            windows = []
            for roundNo, window in sorted(self._canaryWindows.items()):
                gen = self._ledger.get(window["generationNo"])
                windows.append(
                    {
                        "roundNo": roundNo,
                        "generationNo": window["generationNo"],
                        "status": gen.status if gen is not None else "unknown",
                        "windowSeconds": window["windowSeconds"],
                        "elapsedSeconds": round(
                            time.monotonic() - window["startedMonotonic"], 3
                        ),
                        "startedAt": window["startedAtIso"],
                        "lastEvidence": window.get("lastEvidence", "pending"),
                    }
                )
            return {"openWindows": windows, "count": len(windows)}

    # ── P0-③ 断点续跑协议（对照 Agent-S4 driver 的 dispatch 重放） ──

    def resumeInterrupted(self) -> Dict[str, Any]:
        """从世代账本幂等重放在途状态——中断的派发被续跑，而非卡死或绕过。

        1. **canary 观测窗重挂**：账本中 canary 态且带观测窗起点的世代，其
           窗长/应用前参数快照/起点从账本恢复（``_openCanaryWindow`` 落盘的
           运行态），按 wall-clock 折算已观测时长后重新在观测。后续检查点
           照常结算（窗满晋升 / 越界自动回滚——回滚恢复源即账本快照）。
        2. **轮次→世代映射恢复**：所有带 roundNo 的未决世代重新对本轮可见
           （``gateManualApproval`` / ``autoApplyAllowed`` 的门禁在重启后
           依旧咬合，不被打穿）。
        3. **孤儿影子根清扫**：回收上代进程遗留的 ``neurovaShadow-*`` 隔离
           数据根（只认前缀 + 只清早于本进程启动的，本进程在途的不动）。

        幂等：已在本轮映射中的世代不重复恢复；已结算（非 canary）的窗口
        关窗防漏。可在装配时与运行中安全地多次调用。
        """
        resumedCanaries: List[int] = []
        restoredRounds: List[int] = []
        with self._lock:
            for gen in self._ledger.listAll():
                if gen.roundNo is None:
                    continue  # 旧档案（无轮次）：只能靠内存态，无法重放
                roundNo = int(gen.roundNo)
                if roundNo in self._roundGenerations:
                    continue  # 幂等：本轮映射已在（本进程刚开代或已重放）
                self._roundGenerations[roundNo] = gen
                restoredRounds.append(roundNo)
                if (
                    gen.status == GenerationStatus.CANARY.value
                    and gen.deployment is not None
                    and str(gen.deployment.canaryStartedAt or "")
                    and roundNo not in self._canaryWindows
                ):
                    startedIso = gen.deployment.canaryStartedAt
                    windowSeconds = (
                        float(gen.deployment.canaryWindowSeconds or 0.0)
                        or self._resolveCanaryWindowSeconds()
                    )
                    self._canaryWindows[roundNo] = {
                        "generationNo": gen.generationNo,
                        "startedMonotonic": time.monotonic()
                        - self._elapsedSince(startedIso),
                        "startedAtIso": startedIso,
                        "windowSeconds": windowSeconds,
                        "snapshot": dict(gen.deployment.canarySnapshot or {}),
                        "parentNo": gen.parentNo,
                    }
                    resumedCanaries.append(roundNo)
            # 重挂后对账：窗口对应世代已不在观测态（外部处置/账本回放）→ 关窗防漏
            for roundNo in list(self._canaryWindows):
                window = self._canaryWindows[roundNo]
                gen = self._ledger.get(window["generationNo"])
                if gen is None or gen.status != GenerationStatus.CANARY.value:
                    self._canaryWindows.pop(roundNo, None)
        swept = self._sweepOrphanShadowRoots()
        if resumedCanaries or restoredRounds or swept:
            logger.info(
                "世代管线断点续跑: 重挂观测窗 %s, 恢复轮次映射 %s, 清扫孤儿影子根 %d 个",
                sorted(resumedCanaries), sorted(restoredRounds), swept,
            )
        return {
            "resumedCanaries": sorted(resumedCanaries),
            "restoredRounds": sorted(restoredRounds),
            "sweptShadowRoots": swept,
        }

    @staticmethod
    def _elapsedSince(startedAtIso: str) -> float:
        """从 ISO 起点折算已流逝秒数（wall clock；解析失败按 0 起算不虚报）。"""
        try:
            started = datetime.fromisoformat(str(startedAtIso or ""))
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
            return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())
        except (ValueError, TypeError):
            return 0.0

    def _sweepOrphanShadowRoots(self) -> int:
        """清扫上代进程遗留的影子隔离数据根（``neurovaShadow-`` 前缀）。

        只删 mtime 早于本进程启动时刻的目录——本进程在途的影子根不动；
        非目录/无权限的条目跳过不抛（清扫是恢复面，不是关键路径）。
        """
        swept = 0
        try:
            candidates = list(Path(tempfile.gettempdir()).glob(f"{_SHADOW_ROOT_PREFIX}*"))
        except OSError:
            return 0
        for path in candidates:
            try:
                if not path.is_dir():
                    continue
                if path.stat().st_mtime >= _PROCESS_STARTED_AT:
                    continue  # 本进程（或更晚）新起的：不是孤儿
                shutil.rmtree(path, ignore_errors=True)
                swept += 1
            except OSError:
                continue
        return swept

    def _canaryRollbackReason(
        self, readings: Optional[Dict[str, Any]]
    ) -> Optional[str]:
        """窗内回滚判据：先健康阈值（可注入回调），再 should_rollback 单源。

        返回 None＝继续观测；返回字符串＝回滚原因（留痕进 canaryConclusion）。
        """
        if self._canaryHealthCallback is not None:
            try:
                health = self._canaryHealthCallback()
            except Exception as exc:  # noqa: BLE001 - 健康读数失败不造假、如实降级
                logger.warning("金丝雀健康回调执行失败（阈值判据跳过本轮）: %s", exc)
                health = None
            if isinstance(health, dict):
                thresholds = self._canaryThresholds()
                errorRate = health.get("error_rate")
                if isinstance(errorRate, (int, float)) and not isinstance(errorRate, bool):
                    if float(errorRate) > thresholds["max_error_rate"]:
                        return (
                            f"金丝雀健康越界: error_rate={errorRate} > "
                            f"max_error_rate={thresholds['max_error_rate']}"
                        )
                success = health.get("success_rate")
                baseline = health.get("baseline_success_rate")
                if (
                    isinstance(success, (int, float)) and not isinstance(success, bool)
                    and isinstance(baseline, (int, float)) and not isinstance(baseline, bool)
                ):
                    drop = float(baseline) - float(success)
                    if drop > thresholds["min_success_rate_drop"]:
                        return (
                            f"金丝雀健康越界: success_rate 较基线下降 {drop:.4f} > "
                            f"min_success_rate_drop={thresholds['min_success_rate_drop']}"
                        )
        metrics = dict(readings or {})
        if not metrics:
            return None
        manager = self._rollbackManager()
        if manager is None:
            return None
        if manager.should_rollback(metrics):
            hit = [
                f"{key}={metrics[key]}"
                for key in ("convergence_status", "roi", "gain", "e2e_gain")
                if key in metrics
            ]
            if isinstance(metrics.get("case_regressions"), list) and metrics["case_regressions"]:
                hit.append(f"case_regressions={metrics['case_regressions'][:4]}")
            return f"金丝雀观测命中回滚判据(should_rollback): {'；'.join(hit)}"
        return None

    @staticmethod
    def _canaryThresholds() -> Dict[str, float]:
        """回滚阈值族唯一读法（governance_settings.resolveRsiCanaryRollbackThresholds）。"""
        from neurova.security.governance_settings import (
            resolveRsiCanaryRollbackThresholds,
        )

        return resolveRsiCanaryRollbackThresholds()

    def _rollbackManager(self):
        """should_rollback 判据的单一事实源：优先 RSI 编排器手上的那只。"""
        if self._rsi is not None:
            manager = getattr(self._rsi, "rollback_manager", None)
            if manager is not None:
                return manager
        if getattr(self, "_fallbackRollbackManager", None) is None:
            from neurova.evolution.rsi.rollback_manager import RSIRollbackManager

            self._fallbackRollbackManager = RSIRollbackManager()
        return self._fallbackRollbackManager

    def _rollbackArmApplications(self, gen: EvolutionGeneration) -> str:
        """回滚联合世代已应用的文本/代码臂变更；返回错误串（空=全成功）。

        文本：按提案 id 找随行工件 → ``rollbackArtifact`` 恢复基线正文；
        代码：按提案 id 找提案 → ``PrPatchChannel.rollback`` 恢复 scope 快照。
        任何一条回滚失败都必须上抛成错误串——参数已恢复而文本/代码仍在线上
        不能被记成“已回滚”。
        """
        applications = list(getattr(gen, "armApplications", None) or [])
        if not applications:
            return ""
        rsi = self._rsi
        if rsi is None:
            return "无可回滚的 RSI 编排器引用"
        agentId = str(getattr(rsi, "agent_id", "") or "")
        proposer = getattr(rsi, "self_improvement_proposer", None)
        errors: List[str] = []
        for item in applications:
            candidateId = str(item.get("candidate_id") or "")
            kind = str(item.get("kind") or "")
            if not candidateId:
                errors.append(f"{kind or 'unknown'}: 缺 candidate_id")
                continue
            if kind == "text":
                try:
                    from neurova.evolution.eval.service import SkillEvolutionService

                    service = SkillEvolutionService(agentId)
                    service.rollbackProposal(candidateId)
                except Exception as exc:  # noqa: BLE001 - 单条失败汇总上报
                    errors.append(f"text {candidateId}: {exc}")
            elif kind == "patch":
                try:
                    proposal = (
                        next(
                            (
                                row
                                for row in proposer.list_all_proposals()
                                if str(row.proposal_id) == candidateId
                            ),
                            None,
                        )
                        if proposer is not None
                        else None
                    )
                    if proposal is None:
                        errors.append(f"patch {candidateId}: 提案不存在")
                        continue
                    error = str(proposer.prPatchChannel.rollback(proposal) or "")
                    if error:
                        errors.append(f"patch {candidateId}: {error}")
                except Exception as exc:  # noqa: BLE001 - 单条失败汇总上报
                    errors.append(f"patch {candidateId}: {exc}")
            else:
                errors.append(f"{kind or 'unknown'} {candidateId}: 无回滚通道")
        return "; ".join(errors)

    def _publishRollbackSignal(
        self, gen: EvolutionGeneration, reason: str
    ) -> None:
        """S1：金丝雀回滚点发布 g2_regression_cluster（默认关，失败不阻断）。"""
        try:
            from neurova.evolution.harnessn.signal_bus import (
                SignalEvent,
                get_shared_signal_bus,
                signalBusEnabled,
            )

            if not signalBusEnabled():
                return
            get_shared_signal_bus().publish(
                SignalEvent(
                    kind="g2_regression_cluster",
                    severity="high",
                    dedupeKey=f"rollback:{gen.generationNo}",
                    payload={
                        "system": "g2_regression_cluster",
                        "reason": str(reason or "")[:300],
                        "generationNo": gen.generationNo,
                    },
                )
            )
        except Exception as exc:  # noqa: BLE001 - 信号发布失败不阻断回滚
            logger.debug("回滚信号发布失败: %s", exc)

    def _executeCanaryRollback(
        self,
        roundNo: int,
        window: Dict[str, Any],
        gen: EvolutionGeneration,
        reason: str,
    ) -> EvolutionGeneration:
        """窗内越界 → 全自动回滚（无人工确认）：恢复 R1 应用前快照 + 留档。

        恢复路径复用 R1 的 ``_restore_optimizable``；rollback_manager 的
        create_snapshot/execute_rollback 留痕（阶段晋升判据"距上次回滚天数"
        的唯一数据源，工单 004）。回滚后该世代终止，下一代以恢复后的基线为父。
        """
        self._canaryWindows.pop(int(roundNo), None)
        self._publishRollbackSignal(gen, reason)
        snapshot = window.get("snapshot") or {}
        restoreOk = True
        if self._rsi is not None and snapshot:
            snapshotId = self._rsi.rollback_manager.create_snapshot(snapshot)
            # EVO-02：恢复结果必须参与记账——恢复失败时不得记 markRolledBack
            # （账本显示已恢复、线上仍带有害参数），也不留"已执行的回滚"假账。
            restoreOk = bool(self._rsi._restore_optimizable(snapshot))
            if not restoreOk:
                logger.error(
                    "金丝雀回滚恢复失败（snapshot_id=%s）：有害参数仍在线上",
                    snapshotId,
                )
            elif not self._rsi.rollback_manager.execute_rollback(snapshotId):
                logger.error(
                    "金丝雀回滚已执行但 rollback_manager 留痕失败（snapshot_id=%s）",
                    snapshotId,
                )
                restoreOk = False
        parentNo = window.get("parentNo")
        armErrors = self._rollbackArmApplications(gen)
        if armErrors:
            restoreOk = False
            logger.error("联合世代非参数臂回滚失败（部分变更仍在线上）: %s", armErrors)
        if not restoreOk:
            logger.warning(
                "世代 %s 金丝雀越界且自动回滚执行失败，按拒绝留档（不伪装已回滚）: %s",
                gen.generationNo, reason,
            )
            self._ledger.markRejected(
                gen.generationNo,
                f"金丝雀越界自动回滚执行失败（有害参数仍在线上；"
                f"联合世代臂变更见明细）：{reason}"
                + (f"；臂回滚={armErrors}" if armErrors else ""),
            )
        elif parentNo is None:
            # 根代无父代世代可指认：诚实走拒绝留痕，不伪装 rolledBackTo。
            logger.warning(
                "世代 %s 金丝雀越界但无父代可回滚（根代），按拒绝留档: %s",
                gen.generationNo, reason,
            )
            self._ledger.markRejected(
                gen.generationNo, f"金丝雀观测越界且无父代可回滚（根代）：{reason}"
            )
        else:
            logger.warning(
                "世代 %s 金丝雀观测越界，自动回滚至父代 %s: %s",
                gen.generationNo, parentNo, reason,
            )
            self._ledger.markRolledBack(
                gen.generationNo, restoredTo=int(parentNo), reason=reason
            )
        self._autoApplyMetaAfterTerminal()
        return self._ledger.get(gen.generationNo)

    def _promoteCanary(
        self, roundNo: int, window: Dict[str, Any], gen: EvolutionGeneration
    ) -> EvolutionGeneration:
        """窗满无异常 → 晋升生产（markDeployed，promotedAt 落定）。

        观测窗起点（``annotateCanaryWindow`` 落在 deployment 上的
        canaryStartedAt）必须随晋升留痕——否则"观测了多久"在结算后对不上账
        （P1-6 演练一揪出的留痕断点：markDeployed 整体替换 deployment 会把
        起点抹掉，这里显式带过去）。
        """
        self._canaryWindows.pop(int(roundNo), None)
        base = gen.deployment if gen.deployment is not None else DeploymentRef()
        self._ledger.markDeployed(
            gen.generationNo,
            DeploymentRef(
                canaryConclusion=(
                    f"金丝雀观测窗通过（{window['windowSeconds']:.1f}s 无越界），晋升生产"
                ),
                canaryStartedAt=base.canaryStartedAt,
            ),
        )
        logger.info("世代 %s 金丝雀观测窗通过，晋升生产", gen.generationNo)
        self._autoApplyMetaAfterTerminal()
        return self._ledger.get(gen.generationNo)

    def markRolledBack(
        self, generationNo: int, restoredTo: int, reason: str = ""
    ) -> None:
        """部署后回滚留档（deployed/canary → rolledBack，记录回滚落点）。

        金丝雀窗内越界的自动回滚（P1-4）多经 ``canaryCheckpoint`` 走
        ``_executeCanaryRollback``（带恢复动作）；本方法保留为显式留痕入口。
        """
        self._ledger.markRolledBack(generationNo, restoredTo, reason=reason)

    # ── 世代要素构建 ──────────────────────────────────────────

    def _summarizeSignals(
        self, feedbackSignals: Dict[str, Any], convergenceStatus: str
    ) -> List[SignalRef]:
        """本轮反馈信号摘要（为什么改）：只收有证据的系统，占位替身不冒充信号。"""
        refs: List[SignalRef] = []
        for system, signals in (feedbackSignals or {}).items():
            if not isinstance(signals, dict):
                continue
            verdict = signals.get("verdict")
            if isinstance(verdict, dict) and verdict.get("state") == "unevidenced":
                continue  # 缺席闭环系统的占位替身：无证据，不进信号
            bits = []
            for key in ("performance_score", "success_rate", "avg_success_rate", "stability"):
                value = signals.get(key)
                if isinstance(value, (int, float)):
                    bits.append(f"{key}={float(value):.3f}")
            refs.append(
                SignalRef(
                    kind="feedback",
                    ref=str(system),
                    summary="; ".join(bits) or "无量化读数",
                )
            )
        refs.append(
            SignalRef(
                kind="convergence",
                ref="convergence",
                summary=f"status={convergenceStatus or 'unknown'}",
            )
        )
        return refs

    def _changeRefFor(self, optimization: Dict[str, Any]) -> ChangeRef:
        parameter = str(optimization.get("parameter") or "")
        return ChangeRef(
            targetId=self._targetIdFor(optimization),
            kind="parameter",
            ref=f"{parameter}: {optimization.get('current_value')} -> {optimization.get('new_value')}",
            rationale=str(optimization.get("reason") or "RSI 棘轮候选步进（setpoint 梯度）"),
            # A1 对账闭环：预测面随提案落账（提案产出点已在 generate_optimizations
            # 机械生成），实测面留空由 A2 结算点经 annotateAttemptOutcome 回写。
            predictedTargets=[
                str(t) for t in (optimization.get("predicted_targets") or [])
            ],
        )

    def _targetIdFor(self, optimization: Dict[str, Any]) -> str:
        """优化建议 → 注册表 targetId（单一事实源在注册表）。

        当前候选生成只产 L1 参数族候选（generate_optimizations 只遍历
        OPTIMIZABLE_PARAMETERS），统一映射 rsi.parameterFamily；文本/技能
        候选接入时按 kind 扩展映射。
        """
        try:
            return self._registry.get(RSI_PARAMETER_FAMILY_TARGET).targetId
        except Exception:  # noqa: BLE001 - 注册表缺席/未注册 → 保留字面 id 可追溯
            return RSI_PARAMETER_FAMILY_TARGET

    def _shadowChangeFor(
        self, optimization: Dict[str, Any], roundNo: int, index: int
    ) -> ShadowChange:
        """优化建议 → 影子验证候选（L1 参数覆盖路径）。"""
        system = str(optimization.get("system") or "")
        parameter = str(optimization.get("parameter") or "")
        paramName = parameter.split(".", 1)[1] if "." in parameter else parameter
        newValue = optimization.get("new_value")
        overrides = (
            {system: {paramName: newValue}}
            if (system and paramName and newValue is not None)
            else {}
        )
        return ShadowChange(
            changeId=f"gen-r{roundNo}-{index + 1}",
            kind=KIND_PARAMETER,
            targetId=self._targetIdFor(optimization),
            parameterOverrides=overrides,
        )

    def onArmApplyOutcome(
        self,
        *,
        roundNo: int,
        applied: List[Dict[str, Any]],
        failed: List[Dict[str, Any]],
        approver: str = "",
    ) -> Optional[EvolutionGeneration]:
        """非参数臂应用落定：只有**纯文本/代码世代**在此结算晋升/拒绝。

        - 无成功应用 → 世代拒绝（应用失败必须可归因）；
        - 纯非参数世代（无 parameter change）→ 记裁决 + markDeployed，
          部署结论显式写“无参数金丝雀，回滚经各臂通道”；
        - 含 parameter change 的混合世代 → 不在此代参数臂落定：参数应用段
          会在 ``onAutoApplyOutcome``/``onManualApprovalApplied`` 统一开窗，
          这里提前 markDeployed 会绕过参数金丝雀。
        """
        generation = self.generationForRound(int(roundNo))
        if generation is None:
            return None
        if generation.status == GenerationStatus.REJECTED.value:
            return generation
        armApplied = [
            item for item in applied
            if str(item.get("kind") or "") != "parameter"
        ]
        if armApplied:
            generation = self._ledger.recordArmApplications(
                generation.generationNo, armApplied
            )
        if not applied:
            reasons = [
                f"{item.get('source')}/{item.get('candidate_id')}:{item.get('reason')}"
                for item in failed[:4]
            ]
            self._ledger.markRejected(
                generation.generationNo,
                "联合世代文本/代码臂应用全部失败: " + ("; ".join(reasons) or "无成功应用"),
            )
            return self._ledger.get(generation.generationNo)
        if generation.status != GenerationStatus.GATED.value:
            # canary/deployed：参数臂或前一轮已落定，这里只留结果，不重复转移。
            return generation
        hasParameter = any(
            str(getattr(change, "kind", "")) == "parameter"
            for change in generation.changes
        )
        if hasParameter:
            logger.info(
                "世代 %s 含参数变更：非参数臂应用已成功，但晋升等参数应用段统一结算",
                generation.generationNo,
            )
            return generation
        kinds = sorted(
            {
                str(getattr(change, "kind", ""))
                for change in generation.changes
                if str(getattr(change, "kind", "")) != "parameter"
            }
        )
        self._ledger.recordDecision(
            generation.generationNo,
            DecisionRef(
                kind="auto",
                reason=f"非参数臂自动应用（{approver or 'auto'}）",
            ),
        )
        self._ledger.markDeployed(
            generation.generationNo,
            DeploymentRef(
                canaryConclusion=(
                    f"非参数臂（{','.join(kinds) or 'unknown'}）经证据门控自动应用；"
                    "无参数金丝雀，回滚经文本工件/代码快照通道"
                )
            ),
        )
        return self._ledger.get(generation.generationNo)

    def _armChangeRefFor(self, arm: ArmChange) -> ChangeRef:
        """P4 多臂候选 → 谱系变更引用（各自 targetId + 臂来源）。"""
        if arm.kind == "text":
            skillId = str(arm.payload.get("skillId") or "")
            return ChangeRef(
                targetId=f"skill:{skillId}",
                kind="text",
                ref=f"{skillId}: {arm.candidateId}",
                rationale="P4 多臂：文本/技能候选（评测证据绑定验证）",
            )
        targetFile = str(arm.payload.get("targetFile") or "").replace("\\", "/")
        targetId = self._targetIdForLocator(targetFile) or f"l2:{targetFile}"
        return ChangeRef(
            targetId=targetId,
            kind="patch",
            ref=f"{targetFile}: {arm.candidateId}",
            rationale="P4 多臂：外部代码候选（影子补丁预检 + 生效通道）",
        )

    def _shadowChangeForArm(
        self, arm: ArmChange, changeId: str
    ) -> Optional[ShadowChange]:
        """代码臂 → 影子候选；文本臂无子进程验证面，返回 None。"""
        if arm.kind == "text":
            return None
        targetFile = str(arm.payload.get("targetFile") or "").replace("\\", "/")
        targetId = self._targetIdForLocator(targetFile) or f"l2:{targetFile}"
        return ShadowChange(
            changeId=changeId,
            kind=KIND_PATCH,
            targetId=targetId,
            targetFile=targetFile,
            patch=str(arm.payload.get("content") or ""),
        )

    def _textEvidenceResult(
        self, changeId: str, arm: ArmChange
    ) -> ShadowRunResult:
        """文本臂联合验证：冻结证据 + T1 隔离影子，产出 G0/G2/G3 三态判据。

        证据优先级（单一事实源，不并列双读）：

        1. T1 文本影子在 golden 上配对测得结论 ⇒ G2/G3 用**独立重测**读数；
        2. 无 golden / 旧提案无候选正文 / 开关关闭 ⇒ 沿用提案冻结证据
           （P4 既有路径），不因"这个技能没有 golden"把已有证据判死；
        3. 影子尝试过但超时/崩溃/判分不可用 ⇒ ``textShadow`` failed，
           G2/G3 落 unevidenced——不把"没量成"伪装成通过。

        ``run_id`` 缺失或需人工复核的提案在入口直接 failed——自动打包
        世代不接纳无证据文本。
        """
        evidence = arm.payload.get("payload") or {}
        verdicts: Dict[str, GateVerdict] = {}
        runId = str(evidence.get("run_id") or "").strip()
        manual = bool(evidence.get("requires_manual_review"))
        if manual:
            verdicts["textApply"] = GateVerdict.failed(
                "文本提案 requires_manual_review（judge 回退/成本软门），不得自动入代落地"
            )
        elif runId:
            verdicts["textApply"] = GateVerdict.passed(
                f"评测证据已绑定 run={runId}",
                evidence={"run_id": runId, "proposal_id": arm.candidateId},
            )
        else:
            verdicts["textApply"] = GateVerdict.failed(
                "文本提案缺评测 run 证据（run_id 为空），不接纳进联合世代"
            )
        verdicts["textBaseline"] = self._textBaselineVerdict(
            arm, str(evidence.get("baseline_text") or "")
        )
        # 应用前置判据已失败（无 run 证据/需人工复核/基线漂移）时不花影子预算：
        # 世代已注定拒绝，重测也不会改变该结论。
        shadowVerdict: Optional[GateVerdict] = None
        shadowMeasured: Optional[Dict[str, Any]] = None
        if verdicts["textApply"] and verdicts["textBaseline"]:
            shadowVerdict, shadowMeasured = self._textShadowVerdict(arm, evidence)
        if shadowVerdict is not None:
            verdicts["textShadow"] = shadowVerdict
        if shadowMeasured is not None:
            verdicts.update(self._textShadowGates(shadowMeasured))
        elif shadowVerdict is not None and shadowVerdict.state != STATE_PASSED:
            # 影子尝试过但没产出结论：G2/G3 不得静默回落到冻结证据，否则
            # "没量成"会被读成"提案证据仍然成立"。fail-closed 落 unevidenced。
            verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.unevidenced(
                "文本影子未产出业务证据，G2 不沿用冻结读数"
            )
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.unevidenced(
                "文本影子未产出回归证据，G3 不沿用冻结读数"
            )
        else:
            verdicts.update(self._textFrozenGates(evidence))
        return ShadowRunResult(
            changeId=changeId,
            kind="text",
            verdicts=verdicts,
            overall=aggregateOverall(verdicts),
            durationMs=0,
            dataRoot="",
            workspace="evidence",
        )

    def _textFrozenGates(self, evidence: Dict[str, Any]) -> Dict[str, GateVerdict]:
        """P4 冻结证据路径：提案产出时的留出增益与例级门读数。"""
        verdicts: Dict[str, GateVerdict] = {}
        improvement = evidence.get("holdout_improvement")
        if improvement is None:
            improvement = evidence.get("heldout_improvement")
        if isinstance(improvement, (int, float)):
            if float(improvement) > 0.0:
                verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.passed(
                    f"留出集增益 {float(improvement):.4f}",
                    evidence={"holdout_improvement": float(improvement)},
                )
            else:
                verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.failed(
                    f"留出集无实质增益（{float(improvement):.4f}）"
                )
        else:
            verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.unevidenced(
                "文本提案未携带数值留出增益，G2 不冒充通过"
            )
        regressions = evidence.get("case_gate_regressions") or []
        if regressions:
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.failed(
                f"例级回归 {len(regressions)} 条",
                evidence={"regressions": list(regressions)[:8]},
            )
        else:
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.passed(
                "例级不退化门无回归"
            )
        return verdicts

    def _textShadowGates(
        self, measured: Dict[str, Any]
    ) -> Dict[str, GateVerdict]:
        """T1 隔离重测读数 → G2 增益 / G3 例级不退化（与 runner 同一把尺）。

        未量出的单例（``unevidencedCases``/``evalErrors``）两个方向都不记账：
        G3 落 unevidenced，绝不把器械故障写成"无回归"。
        """
        verdicts: Dict[str, GateVerdict] = {}
        improvement = measured.get("improvement")
        cases = int(measured.get("cases") or 0)
        if isinstance(improvement, (int, float)):
            if float(improvement) > 0.0:
                verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.passed(
                    f"文本影子留出增益 {float(improvement):.4f}（{cases} 例）",
                    evidence={
                        "improvement": float(improvement),
                        "baseline_score": measured.get("baselineScore"),
                        "candidate_score": measured.get("candidateScore"),
                        "executor_kind": measured.get("executorKind"),
                        "cases": cases,
                    },
                )
            else:
                verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.failed(
                    f"文本影子无实质增益（{float(improvement):.4f}，{cases} 例）"
                )
        else:
            verdicts[_BUSINESS_VERDICT_KEY] = GateVerdict.unevidenced(
                "文本影子未携带数值增益，G2 不冒充通过"
            )
        regressions = list(measured.get("caseRegressions") or [])
        unevidencedCases = list(measured.get("unevidencedCases") or [])
        evalErrors = int(measured.get("evalErrors") or 0)
        allowance = max(0, int(measured.get("caseAllowance") or 0))
        if evalErrors or unevidencedCases:
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.unevidenced(
                f"文本影子有 {len(unevidencedCases)} 例未量出（评测异常 {evalErrors}），G3 不冒充通过",
                evidence={"unevidenced_cases": unevidencedCases[:8]},
            )
        elif len(regressions) > allowance:
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.failed(
                f"文本影子例级回归 {len(regressions)} 条（容忍 {allowance}）",
                evidence={"regressions": regressions[:8]},
            )
        else:
            verdicts[_REGRESSION_VERDICT_KEY] = GateVerdict.passed(
                f"文本影子例级不退化门无回归（容忍 {allowance}）"
            )
        return verdicts

    def _textShadowVerdict(
        self, arm: ArmChange, evidence: Dict[str, Any]
    ) -> Tuple[Optional[GateVerdict], Optional[Dict[str, Any]]]:
        """T1 文本隔离执行面：在 golden 上配对重测候选/基线正文。

        返回 ``(判据, 实测读数)``：

        - 两个 None = 本轮不追加判据（开关关闭 / 旧提案无候选正文 /
          技能无 golden）——冻结证据路径照旧生效；
        - ``(failed, None)`` = 影子跑过但没产出结论，fail-closed；
        - ``(passed, measured)`` = 实测读数交给 G2/G3 消费。
        """
        from neurova.evolution.harnessn import text_shadow as textShadow

        if not textShadow.textShadowEnabled():
            return None, None
        candidateText = str(evidence.get("candidate_text") or "").strip()
        if not candidateText:
            # 旧提案没把候选正文写进申请载荷：无从重测，保留冻结证据路径。
            return None, None
        skillId = str(arm.payload.get("skillId") or "").strip()
        baselineText = str(evidence.get("baseline_text") or "")
        cases = textShadow.goldenCasesForSkill(skillId)
        if not cases:
            # golden-only：没有 golden 就不冒领"独立重测"；冻结证据仍有效。
            return None, None
        agentId = str(getattr(self._rsi, "agent_id", "") or "")
        try:
            measured = textShadow.run_text_shadow(
                skillId=skillId,
                agentId=agentId,
                candidateText=candidateText,
                baselineText=baselineText,
                cases=cases,
                mode="live",
            )
        except Exception as exc:  # noqa: BLE001 - 影子故障不得伪装成测量
            return GateVerdict.failed(
                f"文本影子执行异常: {type(exc).__name__}: {exc}"
            ), None
        status = str(measured.get("status") or "")
        if status == "measured":
            return GateVerdict.passed(
                "文本影子在 golden 上完成配对重测",
                evidence={
                    "cases": measured.get("cases"),
                    "baseline_score": measured.get("baselineScore"),
                    "candidate_score": measured.get("candidateScore"),
                    "improvement": measured.get("improvement"),
                    "executor_kind": measured.get("executorKind"),
                },
            ), measured
        return GateVerdict.failed(
            f"文本影子未产出结论: {str(measured.get('reason') or status or 'unknown')}",
            evidence={"status": status},
        ), None

    def _textBaselineVerdict(
        self, arm: ArmChange, baseline: str
    ) -> GateVerdict:
        """文本臂应用前新鲜度：提案基线必须仍等于当前技能正文。

        文本臂没有子进程影子，联合世代至少要在开代时现查一次；应用时
        ``SkillEvolutionService._baselineChanged`` 还会再查一次（双闸）。
        """
        skillId = str(arm.payload.get("skillId") or "")
        if not baseline:
            return GateVerdict.unevidenced(
                "文本提案未携带基线正文，无法校验新鲜度"
            )
        if not skillId:
            return GateVerdict.failed("文本提案缺 skillId")
        agentId = str(getattr(self._rsi, "agent_id", "") or "")
        try:
            from neurova.skills.library_service import agentLibrary

            info = agentLibrary(agentId).get_skill_info(skillId)
        except Exception as exc:  # noqa: BLE001 - 技能库不可读按无证据
            return GateVerdict.unevidenced(f"技能库不可读: {exc}")
        if not info:
            return GateVerdict.failed(f"技能不存在: {skillId}")
        config = (info.get("manifest") or {}).get("config") or {}
        current = str(config.get("context_template") or "")
        if current == baseline:
            return GateVerdict.passed(
                "提案基线仍等于当前技能正文",
                evidence={"skill_id": skillId},
            )
        return GateVerdict.failed(
            "基线已变化：提案产出后技能正文被改过，拒绝打包"
        )

    def _parentNo(self) -> Optional[int]:
        """父代 = 当前生产基线（上一部署代）；尚无部署为 None（根代）。"""
        baseline = self._ledger.currentBaseline()
        return baseline.generationNo if baseline is not None else None

    def _ownerAgentId(self) -> str:
        """A1 代内归属：从所挂 RSI 编排器取 agent_id（agent_wiring 装配恒传）。

        agent 单属主租户——归属到 agent 即隔离到租户；编排器无 RSI 回引（测试
        桩形态）时落空串＝无主，消费面按 fail-closed 排除，不冒充归属。
        """
        rsi = self._rsi
        if rsi is None:
            return ""
        return str(getattr(rsi, "agent_id", "") or "").strip()

    def _refreshPolicyProblemHistory(self) -> None:
        """I_2：按轮把 B1 过滤投影刷新进历史证据策略（证据随行增长）。

        只在策略版本消费历史证据时动手（I_0/其他版本不消费投影）；投影带
        当前策略来源（policyContext），I_2 据此区分同期/跨期证据。账本读面
        故障 fail-soft——投影缺席＝无证据逐值等 I_0，不阻断开代。
        """
        policy = getattr(self._rsi, "_candidate_policy", None) if self._rsi else None
        if (
            policy is None
            or getattr(policy, "version", "") not in HISTORY_EVIDENCE_VERSIONS
        ):
            return
        try:
            from .problem_ledger import ProblemLedger

            groups = ProblemLedger(
                self._ledger.listAll(),
                ownerAgentId=self._ownerAgentId(),
                currentPolicyContext=self.currentPolicyContext(),
            ).groupProblems()
            policy.refreshProblemHistory(groups)
        except Exception as exc:  # noqa: BLE001 - 投影故障不阻断开代（无证据诚实降级）
            logger.debug("历史证据投影刷新失败(忽略): %s", exc)

    def _annotateAttemptOutcomes(
        self, gen: EvolutionGeneration, outcome: Dict[str, Any]
    ) -> None:
        """A2 实测回写（对账闭环的回写半边）：结算读数注记回每条 change。

        - ``rolledBack``/``gain`` 来自应用段测量 outcome（自动档与人工通道
          共用 `_applyOptimizationsWithMeasurement`，教义第 7 条：同一份实现）；
        - 归因判定**收口复用**文本臂 ``attribution_hit_rate``（跨臂唯一归因
          机器，教义第 6 条）：仅当结算 outcome 携带逐任务前后读数
          （``task_scores_before``/``task_scores_after``，文本/技能候选接入
          世代管线的预留契约键）且该 change 有预测面时调用；参数族现无逐
          任务读数——诚实降级，不写 hitRate/fixed/missed 键（没测到不冒充
          测过，三态纪律）；
        - 形态先例：``growth_log.validate_application``（lesson 级应用后回写）
          同构不同主语，不并库不复用其存储（方案 §1.4 比对结论）。
        """
        from neurova.evolution.eval.history_ledger import attribution_hit_rate

        rolledBack = bool(outcome.get("rolled_back"))
        gainVal = outcome.get("gain")
        baseScores = outcome.get("task_scores_before")
        candScores = outcome.get("task_scores_after")
        perTask = (
            isinstance(baseScores, dict) and isinstance(candScores, dict)
            and bool(baseScores) and bool(candScores)
        )
        passed = outcome.get("eval_passed")
        total = outcome.get("eval_total")
        for index, change in enumerate(gen.changes):
            record: Dict[str, Any] = {"rolledBack": rolledBack}
            if isinstance(gainVal, (int, float)) and not isinstance(gainVal, bool):
                record["gain"] = float(gainVal)
            if isinstance(passed, int):
                record["passed"] = passed
            if isinstance(total, int):
                record["total"] = total
            if perTask and change.predictedTargets:
                attr = attribution_hit_rate(
                    predicted=list(change.predictedTargets),
                    base_scores=baseScores,
                    cand_scores=candScores,
                )
                if attr.get("hit_rate") is not None:
                    record["hitRate"] = attr["hit_rate"]
                hits = attr.get("hits") or []
                record["fixed"] = list(hits)
                record["missed"] = [
                    str(t) for t in change.predictedTargets if t not in set(hits)
                ]
            self._ledger.annotateAttemptOutcome(gen.generationNo, index, record)

    def _decisionKindFor(self, roundNo: int) -> str:
        """按本轮变更涉及对象的注册表 gateLevel 出裁决类型：
        全部 auto → auto；其余（含注册表查不到的保守情形）→ approval。"""
        gateLevels = set()
        for change in self._roundChanges.get(int(roundNo), []):
            try:
                gateLevels.add(self._registry.get(change.targetId).gateLevel)
            except Exception:  # noqa: BLE001 - 查不到按人工档处理（保守）
                gateLevels.add("approval")
        if gateLevels and gateLevels == {"auto"}:
            return "auto"
        return "approval"

    def _decisionFor(self, roundNo: int, approvedBy: str) -> DecisionRef:
        if self._decisionKindFor(roundNo) == "auto":
            return DecisionRef(kind="auto")
        return DecisionRef(kind="approval", approver=str(approvedBy or ""))

    # ── 门禁链落账 ────────────────────────────────────────────

    def _recordChainVerdicts(
        self, gen: EvolutionGeneration, chain: Dict[str, List[GateVerdict]]
    ) -> None:
        """门禁链结论落账（账本状态机合法全路径：首落 g0 → shadowTesting，
        其余门禁+overall 一并落账 → gated）。"""
        aggregated: Dict[str, GateVerdict] = {}
        for gateKey in (GATE_SURVIVAL, GATE_CONTRACT, GATE_BUSINESS, GATE_REGRESSION, GATE_DOCTRINE):
            verdicts = chain.get(gateKey) or []
            if verdicts and gateKey not in gen.verdicts:
                aggregated[gateKey] = _aggregateGateVerdict(gateKey, verdicts)
        overallList = chain.get(GATE_OVERALL) or []
        if overallList and GATE_OVERALL not in gen.verdicts:
            aggregated[GATE_OVERALL] = overallList[0]
        if not aggregated:
            return
        if GATE_SURVIVAL in aggregated and gen.status == GenerationStatus.PROPOSED.value:
            first = {GATE_SURVIVAL: aggregated.pop(GATE_SURVIVAL)}
            self._ledger.recordVerdicts(gen.generationNo, first)
        if aggregated:
            self._ledger.recordVerdicts(gen.generationNo, aggregated)

    # ── G2/G3 业务/回归判据（ShadowVerify 的 businessCriteria 注入面） ──

    def _defaultBusinessCriteria(
        self, change: ShadowChange, probeVerdicts: Dict[str, GateVerdict]
    ) -> Dict[str, GateVerdict]:
        """G2 业务判据 + G3 回归判据：eval_harness 决策档 A/B（R1 测量机复用）。

        baseline = 当前活值快照（父代基线态）；candidate = 代入候选覆盖后的快照。
        - G2 业务：决策档总分「不升不拒、显著回退拒」——确定性 harness 零采样
          噪声，任何实测下降即回退证据；
        - G3 回归：与父代基线例级 A/B 零退化（复用
          ``eval.runner._caseRegressionReadout`` 共享判据机器，不另造第二套）。
        """
        unevidenced = {
            _BUSINESS_VERDICT_KEY: GateVerdict.unevidenced(
                "G2 业务判据无法取证: 缺评测机或活值快照源（不冒充通过）",
                evidence={"gate": _BUSINESS_VERDICT_KEY},
            ),
            _REGRESSION_VERDICT_KEY: GateVerdict.unevidenced(
                "G3 回归判据无法取证: 缺评测机或活值快照源（不冒充通过）",
                evidence={"gate": _REGRESSION_VERDICT_KEY},
            ),
        }
        harness = self._ensureEvalHarness()
        live = self._liveParamsSnapshot()
        if harness is None or live is None:
            return unevidenced
        try:
            baseline = harness.run(live)
            candidate = harness.run(
                _applyOverridesToSnapshot(live, change.parameterOverrides)
            )
        except Exception as exc:  # noqa: BLE001 - 判据执行异常按 failed 点名
            return {
                _BUSINESS_VERDICT_KEY: GateVerdict.failed(
                    f"G2 业务判据执行异常: {exc}", evidence={"gate": _BUSINESS_VERDICT_KEY}
                ),
                _REGRESSION_VERDICT_KEY: GateVerdict.failed(
                    f"G3 回归判据执行异常: {exc}", evidence={"gate": _REGRESSION_VERDICT_KEY}
                ),
            }
        return {
            _BUSINESS_VERDICT_KEY: self._businessVerdict(baseline, candidate),
            _REGRESSION_VERDICT_KEY: self._regressionVerdict(baseline, candidate),
        }

    @staticmethod
    def _businessVerdict(baseline: Any, candidate: Any) -> GateVerdict:
        baseState = baseline.get("state") if isinstance(baseline, dict) else None
        candState = candidate.get("state") if isinstance(candidate, dict) else None
        if baseState != "measured" or candState != "measured":
            return GateVerdict.unevidenced(
                f"G2 业务判据无实测读数（baseline={baseState}, candidate={candState}）",
                evidence={"gate": _BUSINESS_VERDICT_KEY},
            )
        baseScore = float(baseline.get("score") or 0.0)
        candScore = float(candidate.get("score") or 0.0)
        delta = round(candScore - baseScore, 6)
        if delta < 0:
            return GateVerdict.failed(
                f"G2 业务判据失败: 决策档总分回退 {baseScore:.4f} -> {candScore:.4f}（delta={delta}）",
                evidence={
                    "gate": _BUSINESS_VERDICT_KEY,
                    "baseline": baseScore,
                    "candidate": candScore,
                    "delta": delta,
                },
            )
        return GateVerdict.passed(
            f"G2 业务判据通过: 决策档总分不降（{baseScore:.4f} -> {candScore:.4f}）",
            evidence={
                "gate": _BUSINESS_VERDICT_KEY,
                "baseline": baseScore,
                "candidate": candScore,
                "delta": delta,
            },
        )

    @staticmethod
    def _regressionVerdict(baseline: Any, candidate: Any) -> GateVerdict:
        """G3：与父代基线例级 A/B 零退化（共享判据机器，不另造第二套）。"""
        from neurova.evolution.eval.runner import _caseRegressionReadout

        baseById = {
            c.get("id"): c.get("score") for c in ((baseline or {}).get("cases") or [])
        }
        caseScores: Dict[str, Dict[str, Any]] = {}
        for c in ((candidate or {}).get("cases") or []):
            base = baseById.get(c.get("id"))
            score = c.get("score")
            if base is None or score is None:
                continue
            caseScores[str(c["id"])] = {
                "baseline": base,
                "candidate": score,
                "baseline_failed": False,
                "candidate_failed": False,
            }
        regressions, unevidenced = _caseRegressionReadout(caseScores)
        if regressions:
            return GateVerdict.failed(
                f"G3 回归判据失败: 例级退化 {len(regressions)} 例: {regressions[:6]}",
                evidence={"gate": _REGRESSION_VERDICT_KEY, "regressions": regressions},
            )
        if unevidenced:
            return GateVerdict.unevidenced(
                f"G3 回归判据无证据: {len(unevidenced)} 例无法对照",
                evidence={"gate": _REGRESSION_VERDICT_KEY, "unevidenced": unevidenced},
            )
        return GateVerdict.passed(
            f"G3 回归判据通过: 例级 A/B 零退化（{len(caseScores)} 例对照）",
            evidence={"gate": _REGRESSION_VERDICT_KEY, "compared": len(caseScores)},
        )

    def _ensureEvalHarness(self) -> Optional[Any]:
        if self._evalHarness is None:
            try:
                from neurova.evolution.rsi.eval_harness import RSIEvalHarness

                self._evalHarness = RSIEvalHarness()
            except Exception as exc:  # noqa: BLE001 - 评测机缺席如实降级
                logger.warning("eval_harness 装配失败，G2/G3 判据将落 unevidenced: %s", exc)
                return None
        return self._evalHarness

    def _liveParamsSnapshot(self) -> Optional[Dict[str, Dict[str, Any]]]:
        """当下可优化参数活值快照（G2/G3 的基线态；取自 RSI 编排器同一份派生）。"""
        if self._rsi is None:
            return None
        try:
            return self._rsi._current_live_params()
        except Exception as exc:  # noqa: BLE001 - 快照失败如实降级，不编造基线
            logger.warning("活值快照读取失败，G2/G3 判据将落 unevidenced: %s", exc)
            return None

    # ── 影子执行器与隔离根回收 ────────────────────────────────

    def _shadow(self) -> Any:
        if self._shadowVerify is None:
            self._shadowVerify = ShadowVerify(businessCriteria=self._defaultBusinessCriteria)
        return self._shadowVerify

    def _cleanupShadowRoots(self, roundNo: int) -> None:
        """回收影子隔离数据根（结论已入账/入存，只认 neurovaShadow- 前缀防误删）。"""
        for result in self._roundShadow.get(int(roundNo), {}).values():
            dataRoot = str(getattr(result, "dataRoot", "") or "")
            if dataRoot and Path(dataRoot).name.startswith(_SHADOW_ROOT_PREFIX):
                shutil.rmtree(dataRoot, ignore_errors=True)
