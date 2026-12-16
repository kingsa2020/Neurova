"""世代账本（P0-3）—— 递归自进化「时间递归」的载体。

设计出处：``docs/04-plans/2026-11-21-recursive-self-evolution-plan.md``
§2.3（世代模型）/ §3.2（generation_ledger 完整设计）/ §6 P0-3。

世代（``EvolutionGeneration``）是跨臂代际因果的唯一记账单元：
为什么改（``signals``）、改了什么（``changes``）、各门禁三态结论
（``verdicts``）、裁决（``decision``）、部署与回滚（``deployment``）。
RSI 既有的回执/指标/摘要继续各司其职，本账本不复制它们的数据。

状态机（转移合法性单源 ``_ACTION_TRANSITIONS``，纪律沿
``neurova/evolution/proposal_lifecycle.py``：非法转移抛错点名当前态与期望态，
不静默）::

    proposed → shadowTesting → gated → canary → deployed
        ↘ rejected（任一未部署环节可拒，留档）
    canary → rolledBack（P1-4：金丝雀观测窗内越界自动回滚，留档）
    deployed → rolledBack（留档）

rejected / rolledBack 是终态：只留档，不再转移。

持久化：落盘路径由 env ``NEUROVA_EVOLUTION_GENERATIONS`` 指定；未配置时
纯内存零 IO（沿 ``rsi/rollback_manager`` 的 ``ROLLBACK_STATE_ENV`` 同款约定，
防止几十个单测把仓库 data/ 变成状态污染源）。写入原子（tmp + os.replace）；
落盘文件损坏时回退空态并告警，不阻断进程启动。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from neurova.core.logger import get_logger
from neurova.evolution.rsi.gate_verdict import GateVerdict

logger = get_logger(__name__)

__all__ = [
    "DECISION_KINDS",
    "GENERATIONS_STATE_ENV",
    "POLICY_CONTEXT_KEYS",
    "ChangeRef",
    "DecisionRef",
    "DeploymentRef",
    "EvolutionGeneration",
    "GenerationLedger",
    "GenerationStatus",
    "GenerationTransitionError",
    "SignalRef",
    "normalizePolicyContext",
    "resolveGenerationsPersistencePath",
    "resolveGenerationsStatePath",
    "safeFileName",
    "samePolicyContext",
]

_PAYLOAD_VERSION = 3

#: 尝试级策略来源（policyContext）的已知键单一事实源：产生该尝试时 agent 所用
#: 的策略模型身份。只认这两个键；空值/未知键不落（取不到就如实空，不编造）。
POLICY_CONTEXT_KEYS = ("provider", "model")


def normalizePolicyContext(raw: Any) -> Dict[str, str]:
    """策略来源归一：只留 provider/model 的非空去空白字符串，其余丢弃。

    单一事实源：开代落账、投影标注、读面出街都走这一份；空结果＝来源未知。
    """
    if not isinstance(raw, dict):
        return {}
    normalized: Dict[str, str] = {}
    for key in POLICY_CONTEXT_KEYS:
        value = raw.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            normalized[key] = text
    return normalized


def samePolicyContext(
    attemptContext: Any, currentContext: Any
) -> Optional[bool]:
    """尝试来源与当前策略上下文是否同期（三态：True 同期 / False 跨期 / None 未知）。

    诚实边界：未知不冒充同期也不冒充跨期——任一侧无可用来源、共同键无交集或
    只有一侧可知时返回 None（消费方按无来源旧行兼容语义处理）；仅当双方共同
    已知的键全部一致才判同期，出现分歧即判跨期。
    """
    attempt = normalizePolicyContext(attemptContext)
    current = normalizePolicyContext(currentContext)
    if not attempt or not current:
        return None
    compared = False
    for key in POLICY_CONTEXT_KEYS:
        left = attempt.get(key)
        right = current.get(key)
        if left and right:
            compared = True
            if left != right:
                return False
        elif left or right:
            return None  # 只有一侧已知：无法判定同期
    return True if compared else None

# 世代账本落盘路径开关。未显式设置时不做任何 IO ——
# 与 NEUROVA_EVOLUTION_ROLLBACK / NEUROVA_EVOLUTION_RSI_SUMMARIES 同款约定。
GENERATIONS_STATE_ENV = "NEUROVA_EVOLUTION_GENERATIONS"


def resolveGenerationsStatePath() -> Optional[Path]:
    """世代账本落盘路径；未配置环境变量时返回 None（调用方据此零 IO）。"""
    env_path = os.environ.get(GENERATIONS_STATE_ENV)
    return Path(env_path) if env_path else None


#: 生产装配的默认落点目录（数据根内，按 agent 一文件）——治理状态不得因
#: 重启而丢失，且多 agent 并跑不得互写覆盖（A0）。
_GENERATIONS_DIR_LANDING = ("evolution", "rsi_generations")
#: A0 之前的扁平单文件落点（无 agent 归属段）——仅作 legacy 检测与人工核查
#: 之用，本仓代码不再向它写入。
_LEGACY_FLAT_LANDING = ("evolution", "rsi_generations.json")

_ENV_SHARED_WARNED = False


def safeFileName(name: str) -> str:
    """文件名安全化（单一事实源）：非 ``[alnum - _ .]`` 字符一律替为下划线。

    语义与原 ``shadow_verify._safeFileName`` 逐字符一致（R7 收口：本函数为
    唯一实现，shadow_verify 已退役其私有副本改为委托）。分隔符被替出后
    天然不可能表达路径穿越——调用方仍须把它当作**单文件名**使用。
    """
    cleaned = "".join(
        ch if (ch.isalnum() or ch in "-_.") else "_" for ch in str(name)
    )
    return cleaned or "change"


def resolveGenerationsPersistencePath(agentId: Optional[str] = None) -> Optional[Path]:
    """生产装配的世代账本落盘路径（EVO-03：默认持久化，可显式关闭）。

    A0 起按 agent 一文件（``rsi_generations/<safeFileName(agentId)>.json``）：
    生产装配下每 agent 各建账本实例，共享同一扁平文件会整文件 tmp+replace
    相互写覆盖、读侧混入他 agent 行——分文件是写覆盖的根因处修复。
    三级口径：
    1. env ``NEUROVA_EVOLUTION_GENERATIONS`` 显式路径——既有部署零漂移；
       显式共享同一路径属部署者显式选择，启动警告一次（混写责任随显式选择）；
    2. 治理设置 `rsi_rollback_persistence_enabled` 开（默认）→ 数据根派生
       per-agent 默认 ``evolution/rsi_generations/<agentId>.json``
       （测试随 NEUROVA_DATA_DIR 隔离）；检测到旧版扁平文件且新文件缺席时
       **默认不迁移**（fail-closed：盲迁移会把无归属行错误 stamp 给导入方），
       旧文件原样保留可人工核查，显式导入通道随 A1 ownerAgentId 字段落地；
    3. 设置关或归属缺失（agentId 为空）→ None：退化为内存账本——
       归属缺失宁可内存态也不落共享文件（点名告警，不静默）。

    与 `resolveGenerationsStatePath` 的分工：后者是**构造缺省**（未配置零 IO，
    供测试直接 `GenerationLedger()` 隔离），本函数是**生产装配**入口（默认落盘）。
    """
    global _ENV_SHARED_WARNED
    env_path = os.environ.get(GENERATIONS_STATE_ENV)
    if env_path:
        if not _ENV_SHARED_WARNED:
            _ENV_SHARED_WARNED = True
            logger.warning(
                "世代账本使用 env 显式路径 %s：多 agent 指向同一路径时混写责任"
                "随显式选择（A0 默认落点已按 agent 分文件）", env_path,
            )
        return Path(env_path)
    from neurova.evolution.evolution_settings import load_settings

    if not load_settings().rsi_rollback_persistence_enabled:
        return None
    from neurova.core.data_root import dataLanding

    owner = str(agentId or "").strip()
    if not owner:
        logger.warning(
            "世代账本归属缺失（agentId 为空），退化为内存态——不落共享文件"
            "（A0 写覆盖根修：宁可内存态也不混写）"
        )
        return None

    landing = dataLanding(*_GENERATIONS_DIR_LANDING, safeFileName(owner) + ".json",
                          legacy=())
    if not landing.exists():
        legacyFlat = dataLanding(*_LEGACY_FLAT_LANDING, legacy=())
        if legacyFlat.exists():
            if _legacyImportEnabled():
                _importLegacyGenerations(landing, legacyFlat, owner)
            else:
                logger.warning(
                    "检测到旧版扁平世代账本 %s（无 agent 归属段）：按 A0 fail-closed"
                    " 默认不迁移，新账本 %s 空起；旧文件原样保留可人工核查"
                    "（显式导入见设置键 rsi_generations_legacy_import_enabled）",
                    legacyFlat, landing,
                )
    return landing


def _legacyImportEnabled() -> bool:
    """legacy 显式导入开关（活旋钮：调用时读设置，不缓存）。"""
    from neurova.evolution.evolution_settings import load_settings

    return bool(
        getattr(load_settings(), "rsi_generations_legacy_import_enabled", False)
    )


def _importLegacyGenerations(
    landing: Path, legacyFlat: Path, ownerAgentId: str
) -> None:
    """A0 偏离补齐（随 A1 落地）：legacy 扁平账本显式导入并 stamp 归属。

    纪律：
    - 仅当 per-agent 文件缺席时调用（调用方保证）——导入是一次性单向选择，
      不覆盖既有 per-agent 账；
    - 逐行 stamp ``ownerAgentId=导入 agent``（仅补空缺归属，已有归属不动）；
    - 旧文件原样保留不删（人工核查/撤销路径）；
    - 读取/落盘任何失败 fail-closed 不导入（宁可空起也不半份导入）。
    """
    try:
        raw = json.loads(legacyFlat.read_text(encoding="utf-8"))
        gens = [g for g in (raw.get("generations") or []) if isinstance(g, dict)]
    except (OSError, ValueError, TypeError) as exc:
        logger.warning(
            "legacy 世代账本读取失败，fail-closed 不导入: %s (%s)",
            legacyFlat, exc,
        )
        return
    stamped = 0
    for g in gens:
        if not str(g.get("ownerAgentId", "") or "").strip():
            g["ownerAgentId"] = ownerAgentId
            stamped += 1
    payload = {"version": _PAYLOAD_VERSION, "generations": gens}
    try:
        landing.parent.mkdir(parents=True, exist_ok=True)
        tmp = landing.with_suffix(landing.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, landing)
    except OSError as exc:
        logger.warning("legacy 世代账本导入落盘失败: %s (%s)", landing, exc)
        return
    logger.warning(
        "legacy 世代账本已显式导入并归属到 %s：共 %d 代（stamp %d；"
        "rsi_generations_legacy_import_enabled；旧文件 %s 原样保留）",
        ownerAgentId, len(gens), stamped, legacyFlat,
    )


def _utcNowIso() -> str:
    return datetime.now(timezone.utc).isoformat()


class GenerationStatus(str, Enum):
    """世代状态（规范值）。状态机见模块 docstring。"""

    PROPOSED = "proposed"
    SHADOW_TESTING = "shadowTesting"
    GATED = "gated"
    CANARY = "canary"
    DEPLOYED = "deployed"
    REJECTED = "rejected"
    ROLLED_BACK = "rolledBack"


class GenerationTransitionError(ValueError):
    """非法世代状态转移、非法状态值或非法世代引用。"""


_STATUS_ORDER = (
    GenerationStatus.PROPOSED,
    GenerationStatus.SHADOW_TESTING,
    GenerationStatus.GATED,
    GenerationStatus.CANARY,
    GenerationStatus.DEPLOYED,
    GenerationStatus.REJECTED,
    GenerationStatus.ROLLED_BACK,
)

# 转移合法性单源：动作 → {合法发起态: 落定态}。
# 新增转移只许改这张表并同步其消费方，不许在调用点各写各的 if。
_ACTION_TRANSITIONS: Dict[str, Dict[GenerationStatus, GenerationStatus]] = {
    # 落判据：首批判据落账即进入影子验证；门禁链结论齐备即完成 gating
    "recordVerdicts": {
        GenerationStatus.PROPOSED: GenerationStatus.SHADOW_TESTING,
        GenerationStatus.SHADOW_TESTING: GenerationStatus.GATED,
    },
    # 裁决放行：门禁齐备后 auto/approval 决定进入金丝雀观测
    "recordDecision": {GenerationStatus.GATED: GenerationStatus.CANARY},
    # 晋升：金丝雀观测窗通过 → 部署生产
    "markDeployed": {GenerationStatus.CANARY: GenerationStatus.DEPLOYED},
    # 拒绝：任一未部署环节可拒，留档
    "markRejected": {
        GenerationStatus.PROPOSED: GenerationStatus.REJECTED,
        GenerationStatus.SHADOW_TESTING: GenerationStatus.REJECTED,
        GenerationStatus.GATED: GenerationStatus.REJECTED,
        GenerationStatus.CANARY: GenerationStatus.REJECTED,
    },
    # 回滚：已部署代或金丝雀观测中的代可回滚，留档（P1-4：窗内越界
    # 自动回滚发生在 canary 态——观测窗内参数已应用，回滚是恢复安全态）。
    "markRolledBack": {
        GenerationStatus.DEPLOYED: GenerationStatus.ROLLED_BACK,
        GenerationStatus.CANARY: GenerationStatus.ROLLED_BACK,
    },
}


def _requireTransition(current: str, action: str) -> str:
    """校验 action 可从 current 发起，返回落定态；非法转移点名报错。"""
    table = _ACTION_TRANSITIONS[action]
    target = table.get(current)
    if target is None:
        if current not in _STATUS_ORDER:
            raise GenerationTransitionError(f"非法世代状态: {current!r}")
        expected = "、".join(s.value for s in _STATUS_ORDER if s in table)
        raise GenerationTransitionError(
            f"非法状态转移：当前状态 {current}，{action} 仅允许从 {expected} 态发起"
        )
    return target.value


DECISION_KINDS = ("auto", "approval", "rejected")

#: ``annotateAttemptOutcome`` 的键集白名单（A1）：A2 结算点写入的实测字段。
#: 新增实测字段只许改这张表并同步其消费方（B1 投影/A3 读面），不许在
#: 调用点各写各的键（单一事实源）。
_OBSERVED_OUTCOME_KEYS = frozenset({
    "fixed",      # 预测命中（实测修好的对象）
    "missed",     # 预测未命中
    "hitRate",    # 命中率（None＝无逐任务读数，没测到不冒充测过）
    "passed",
    "total",
    "gain",       # 本轮实测增益
    "rolledBack", # 是否触发回滚判据
})


@dataclass(frozen=True)
class SignalRef:
    """一条「为什么改」的信号引用（教训/评测失败/反馈/守卫）。"""

    kind: str
    ref: str = ""
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "ref": self.ref, "summary": self.summary}

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "SignalRef":
        return cls(
            kind=str(raw.get("kind", "")),
            ref=str(raw.get("ref", "")),
            summary=str(raw.get("summary", "")),
        )


@dataclass(frozen=True)
class ChangeRef:
    """一条「改了什么」的变更引用（targetId + 补丁/参数引用 + 理由）。

    A1 对账闭环字段（预测在提案产出点写、实测在结算点回写）：
    - ``predictedTargets``：本轮候选预期修复/接近的对象清单——提案时落定，
      评测前可见（机械推导或提案端自带，不冒充 LLM 根因假设）；
    - ``observedOutcome``：实测回写载体，仅 ``annotateAttemptOutcome`` 可写
      （键集白名单，任何状态含终态可注，最后写胜）。
    """

    targetId: str
    kind: str = ""
    ref: str = ""
    rationale: str = ""
    predictedTargets: List[str] = field(default_factory=list)
    observedOutcome: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "targetId": self.targetId,
            "kind": self.kind,
            "ref": self.ref,
            "rationale": self.rationale,
            "predictedTargets": list(self.predictedTargets),
            "observedOutcome": dict(self.observedOutcome),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ChangeRef":
        raw_targets = raw.get("predictedTargets")
        raw_outcome = raw.get("observedOutcome")
        return cls(
            targetId=str(raw.get("targetId", "")),
            kind=str(raw.get("kind", "")),
            ref=str(raw.get("ref", "")),
            rationale=str(raw.get("rationale", "")),
            predictedTargets=(
                [str(t) for t in raw_targets] if isinstance(raw_targets, list) else []
            ),
            observedOutcome=(
                dict(raw_outcome) if isinstance(raw_outcome, dict) else {}
            ),
        )


@dataclass(frozen=True)
class DecisionRef:
    """裁决引用：auto / approval(approver) / rejected(reason)。

    approval 必须记录非空审批人（人类评审主 gate，沿 proposal_lifecycle 纪律）；
    rejected 必须写明 reason，杜绝无理由的否决。
    """

    kind: str
    approver: str = ""
    reason: str = ""

    def __post_init__(self) -> None:
        if self.kind not in DECISION_KINDS:
            raise ValueError(
                f"非法裁决类型 {self.kind!r}，只接受 {DECISION_KINDS}"
            )
        if self.kind == "approval" and not self.approver.strip():
            raise ValueError("approval 裁决必须记录非空审批人（人类评审主 gate）")
        if self.kind == "rejected" and not self.reason.strip():
            raise ValueError("rejected 裁决必须写明 reason")

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "approver": self.approver, "reason": self.reason}

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "DecisionRef":
        return cls(
            kind=str(raw.get("kind", "")),
            approver=str(raw.get("approver", "")),
            reason=str(raw.get("reason", "")),
        )


@dataclass(frozen=True)
class DeploymentRef:
    """部署引用：金丝雀观测结论 / 观测窗起点 / 晋升时刻 / 回滚落点。"""

    promotedAt: str = ""
    canaryConclusion: str = ""
    rolledBackTo: Optional[int] = None
    # P1-4：金丝雀观测窗起点（ISO 时刻）。观测窗内参数已应用（受限发布），
    # 起点随世代落盘，晋升/回滚结论据此可对账。
    canaryStartedAt: str = ""
    # P0-③ 断点续跑：观测窗运行态随世代落盘——窗长与**应用前参数快照**。
    # 快照是重启后自动回滚的恢复源（不落盘＝重启后安全态回不去）。
    canaryWindowSeconds: float = 0.0
    canarySnapshot: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "promotedAt": self.promotedAt,
            "canaryConclusion": self.canaryConclusion,
            "rolledBackTo": self.rolledBackTo,
            "canaryStartedAt": self.canaryStartedAt,
            "canaryWindowSeconds": self.canaryWindowSeconds,
            "canarySnapshot": self.canarySnapshot,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "DeploymentRef":
        rolled_back_to = raw.get("rolledBackTo")
        snapshot = raw.get("canarySnapshot")
        return cls(
            promotedAt=str(raw.get("promotedAt", "")),
            canaryConclusion=str(raw.get("canaryConclusion", "")),
            rolledBackTo=None if rolled_back_to is None else int(rolled_back_to),
            canaryStartedAt=str(raw.get("canaryStartedAt", "")),
            canaryWindowSeconds=float(raw.get("canaryWindowSeconds") or 0.0),
            canarySnapshot=dict(snapshot) if isinstance(snapshot, dict) else {},
        )


@dataclass
class EvolutionGeneration:
    """一代演化尝试的完整档案（谱系主键 generationNo）。"""

    generationNo: int
    parentNo: Optional[int]
    basisCommit: str
    createdAt: str
    signals: List[SignalRef] = field(default_factory=list)
    changes: List[ChangeRef] = field(default_factory=list)
    verdicts: Dict[str, GateVerdict] = field(default_factory=dict)
    decision: Optional[DecisionRef] = None
    deployment: Optional[DeploymentRef] = None
    status: str = GenerationStatus.PROPOSED.value
    # P0-③ 断点续跑：产生本代的 RSI 迭代轮次（随世代落盘）。重启后轮次→世代
    # 映射与观测窗据此从账本重放，不依赖进程内存。
    roundNo: Optional[int] = None
    # A1 代内归属（租户隔离前置）：开代时由世代编排器从所挂 RSI 编排器取
    # agent_id 落账。agent 单属主租户——归属到 agent 即隔离到租户；空串＝
    # 无主（A0 之前的旧档案），消费面按 fail-closed 排除，不冒充本作用域证据。
    ownerAgentId: str = ""
    # P4-1 后续：联合世代里已应用的文本/代码臂候选（金丝雀回滚联动）。
    # 形状 [{"source","candidate_id","kind","approver"}]；参数臂不在其中。
    armApplications: List[Dict[str, Any]] = field(default_factory=list)
    # P6-1/P6-3 前置：每代遥测（wallMs/tokenDelta/shadowConcurrencyPeak）。
    # 无读数=空 dict，不伪造 0。
    telemetry: Dict[str, Any] = field(default_factory=dict)
    # 尝试级策略来源（policyContext）：产生本代时的策略模型身份（provider/model）。
    # 空 dict＝取不到（不编造）；跨期证据隔离以该字段为判据（未知按无来源旧行）。
    policyContext: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "generationNo": self.generationNo,
            "parentNo": self.parentNo,
            "basisCommit": self.basisCommit,
            "createdAt": self.createdAt,
            "signals": [s.to_dict() for s in self.signals],
            "changes": [c.to_dict() for c in self.changes],
            "verdicts": {k: v.to_dict() for k, v in self.verdicts.items()},
            "decision": self.decision.to_dict() if self.decision is not None else None,
            "deployment": self.deployment.to_dict() if self.deployment is not None else None,
            "status": self.status,
            "roundNo": self.roundNo,
            "ownerAgentId": self.ownerAgentId,
            "armApplications": [dict(item) for item in self.armApplications],
            "telemetry": dict(self.telemetry),
            "policyContext": normalizePolicyContext(self.policyContext),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "EvolutionGeneration":
        verdicts_raw = raw.get("verdicts") or {}
        decision_raw = raw.get("decision")
        deployment_raw = raw.get("deployment")
        return cls(
            generationNo=int(raw["generationNo"]),
            parentNo=None if raw.get("parentNo") is None else int(raw["parentNo"]),
            basisCommit=str(raw.get("basisCommit", "")),
            createdAt=str(raw.get("createdAt", "")),
            signals=[_coerceSignal(s) for s in (raw.get("signals") or [])],
            changes=[_coerceChange(c) for c in (raw.get("changes") or [])],
            verdicts={str(k): _coerceVerdict(v) for k, v in verdicts_raw.items()},
            decision=None if decision_raw is None else _coerceDecision(decision_raw),
            deployment=(
                None if deployment_raw is None else _coerceDeployment(deployment_raw)
            ),
            status=str(raw.get("status", GenerationStatus.PROPOSED.value)),
            roundNo=None if raw.get("roundNo") is None else int(raw["roundNo"]),
            ownerAgentId=str(raw.get("ownerAgentId", "") or ""),
            armApplications=[
                dict(item)
                for item in (raw.get("armApplications") or [])
                if isinstance(item, dict)
            ],
            telemetry=dict(raw.get("telemetry") or {}),
            policyContext=normalizePolicyContext(raw.get("policyContext")),
        )


def _coerceSignal(raw: Any) -> SignalRef:
    if isinstance(raw, SignalRef):
        return raw
    if isinstance(raw, dict):
        return SignalRef.from_dict(raw)
    raise ValueError(f"非法信号引用载荷: {raw!r}")


def _coerceChange(raw: Any) -> ChangeRef:
    if isinstance(raw, ChangeRef):
        return raw
    if isinstance(raw, dict):
        return ChangeRef.from_dict(raw)
    raise ValueError(f"非法变更引用载荷: {raw!r}")


def _coerceVerdict(raw: Any) -> GateVerdict:
    if isinstance(raw, GateVerdict):
        return raw
    if isinstance(raw, dict):
        return GateVerdict.of(
            state=str(raw.get("state", GateVerdict.STATE_PASSED)),
            reason=str(raw.get("reason", "")),
            evidence=raw.get("evidence"),
        )
    raise ValueError(f"非法判据载荷: {raw!r}")


def _coerceDecision(raw: Any) -> DecisionRef:
    if isinstance(raw, DecisionRef):
        return raw
    if isinstance(raw, dict):
        return DecisionRef.from_dict(raw)
    raise ValueError(f"非法裁决载荷: {raw!r}")


def _coerceDeployment(raw: Any) -> DeploymentRef:
    if isinstance(raw, DeploymentRef):
        return raw
    if isinstance(raw, dict):
        return DeploymentRef.from_dict(raw)
    raise ValueError(f"非法部署载荷: {raw!r}")


class GenerationLedger:
    """跨臂代际因果账本。

    线程安全（RLock）；落盘行为见模块 docstring：env 未配置时纯内存零 IO，
    配置后每次变更原子落盘，损坏文件回退空态不阻断。
    """

    def __init__(self, *, statePath: Optional[Path] = None):
        self._lock = threading.RLock()
        self._statePath = (
            statePath if statePath is not None else resolveGenerationsStatePath()
        )
        self._generations: Dict[int, EvolutionGeneration] = {}
        self._load()

    @property
    def statePath(self) -> Optional[Path]:
        """落盘路径只读面（None＝纯内存）。治理读面据此答"重启后还在不在"。"""
        return self._statePath

    # ── 开代与查询 ────────────────────────────────────────────

    def openGeneration(
        self,
        parentNo: Optional[int],
        signals: Optional[Iterable[Any]],
        changes: Optional[Iterable[Any]],
        basisCommit: str,
        roundNo: Optional[int] = None,
        ownerAgentId: Optional[str] = None,
        policyContext: Optional[Dict[str, Any]] = None,
    ) -> EvolutionGeneration:
        """开启新一代：status=proposed，世代序号自增；parentNo 必须可解析。

        ``roundNo``（P0-③）：产生本代的 RSI 迭代轮次，随世代落盘——断点续跑
        据此从账本重建「轮次→世代」映射，不依赖进程内存。
        ``ownerAgentId``（A1 代内归属）：开代方传入的 agent 归属，随世代落盘；
        缺省为空＝无主（消费面按 fail-closed 排除），编排器恒传，不冒充归属。
        ``policyContext``（尝试级策略来源）：产生本代的策略模型身份
        （provider/model），归一只留已知非空键；缺省/取不到为空（不编造）。
        """
        with self._lock:
            if parentNo is not None and int(parentNo) not in self._generations:
                raise ValueError(f"父代 {parentNo} 不存在于账本，谱系引用必须可解析")
            gen = EvolutionGeneration(
                generationNo=self._nextNo(),
                parentNo=None if parentNo is None else int(parentNo),
                basisCommit=str(basisCommit or ""),
                createdAt=_utcNowIso(),
                signals=[_coerceSignal(s) for s in (signals or [])],
                changes=[_coerceChange(c) for c in (changes or [])],
                roundNo=None if roundNo is None else int(roundNo),
                ownerAgentId=str(ownerAgentId or "").strip(),
                policyContext=normalizePolicyContext(policyContext),
            )
            self._generations[gen.generationNo] = gen
            self._persist()
            return gen

    def get(self, generationNo: int) -> Optional[EvolutionGeneration]:
        """按序号取代；不存在返回 None（查询面不抛）。"""
        with self._lock:
            return self._generations.get(int(generationNo))

    def currentBaseline(self) -> Optional[EvolutionGeneration]:
        """当前生产基线 = 序号最大的 deployed 代；尚无部署返回 None（不编造）。"""
        with self._lock:
            deployed = [
                g
                for g in self._generations.values()
                if g.status == GenerationStatus.DEPLOYED.value
            ]
            if not deployed:
                return None
            return max(deployed, key=lambda g: g.generationNo)

    def lineage(self, generationNo: int) -> List[EvolutionGeneration]:
        """从指定代起向上回溯父链（含自身），直到根代；环引用截断防死循环。"""
        with self._lock:
            chain: List[EvolutionGeneration] = []
            seen = set()
            cursor = self._require(generationNo)
            while cursor is not None and cursor.generationNo not in seen:
                seen.add(cursor.generationNo)
                chain.append(cursor)
                cursor = (
                    self._generations.get(cursor.parentNo)
                    if cursor.parentNo is not None
                    else None
                )
            return chain

    def listAll(self) -> List[EvolutionGeneration]:
        """全部世代按序号升序（P1-5 治理读面的只读访问器；查询面不抛）。

        P0-3 的账本接口只有逐代 get / 基线 / 谱系，列表读面（governance
        GET /rsi/generations）需要一个全量枚举口——最小追加，不改任何
        状态转移逻辑。
        """
        with self._lock:
            return [self._generations[no] for no in sorted(self._generations)]

    # ── 状态转移 ──────────────────────────────────────────────

    def recordVerdicts(self, generationNo: int, verdicts: Dict[str, Any]) -> None:
        """落账门禁三态结论：proposed→shadowTesting（影子判据），再→gated（门禁链齐备）。"""
        if not verdicts:
            raise ValueError("recordVerdicts 必须携带至少一条判据，空落账即无声降级")
        with self._lock:
            gen = self._require(generationNo)
            target = _requireTransition(gen.status, "recordVerdicts")
            for name, verdict in verdicts.items():
                gen.verdicts[str(name)] = _coerceVerdict(verdict)
            gen.status = target
            self._persist()

    def recordDecision(self, generationNo: int, decision: Any) -> None:
        """落账裁决：gated→canary（auto/approval 放行进金丝雀）。

        kind=rejected 的裁决统一路由到 markRejected 通道（单一事实源）。
        """
        with self._lock:
            gen = self._require(generationNo)
            ref = _coerceDecision(decision)
            if ref.kind == "rejected":
                self._markRejectedLocked(gen, ref.reason or "裁决拒绝")
                return
            target = _requireTransition(gen.status, "recordDecision")
            gen.decision = ref
            gen.status = target
            self._persist()

    def recordArmApplications(
        self, generationNo: int, applications: Any
    ) -> "EvolutionGeneration":
        """登记联合世代已应用的文本/代码臂候选（幂等按 candidate_id+kind 去重）。

        金丝雀回滚据此恢复非参数变更；参数臂不在此登记（走参数快照）。
        """
        with self._lock:
            gen = self._require(generationNo)
            byKey = {
                (str(item.get("candidate_id") or ""), str(item.get("kind") or "")): dict(item)
                for item in gen.armApplications
                if isinstance(item, dict)
            }
            for item in applications or []:
                if not isinstance(item, dict):
                    continue
                key = (
                    str(item.get("candidate_id") or ""),
                    str(item.get("kind") or ""),
                )
                if not key[0]:
                    continue
                byKey[key] = dict(item)
            gen.armApplications = list(byKey.values())
            self._persist()
            return gen

    def recordGenerationTelemetry(
        self, generationNo: int, telemetry: Dict[str, Any]
    ) -> "EvolutionGeneration":
        """合并写入每代遥测（wallMs/tokenDelta/shadowConcurrencyPeak）。"""
        with self._lock:
            gen = self._require(generationNo)
            merged = dict(gen.telemetry or {})
            for key, value in (telemetry or {}).items():
                merged[str(key)] = value
            gen.telemetry = merged
            self._persist()
            return gen

    def markDeployed(self, generationNo: int, deployment: Any) -> None:
        """晋升生产：canary→deployed；未给 promotedAt 时自动补当前时刻。"""
        with self._lock:
            gen = self._require(generationNo)
            ref = _coerceDeployment(deployment)
            target = _requireTransition(gen.status, "markDeployed")
            if not ref.promotedAt:
                ref = replace(ref, promotedAt=_utcNowIso())
            gen.deployment = ref
            gen.status = target
            self._persist()

    def markRejected(self, generationNo: int, reason: str) -> None:
        """拒绝留档：任一未部署环节可发起；必须写明理由。"""
        if not str(reason or "").strip():
            raise ValueError("拒绝必须写明 reason，否则又变成一次无人能解释的降级")
        with self._lock:
            gen = self._require(generationNo)
            self._markRejectedLocked(gen, str(reason))

    def markRolledBack(
        self, generationNo: int, restoredTo: int, reason: str = ""
    ) -> None:
        """回滚留档：deployed/canary → rolledBack，记录回滚落点 restoredTo。

        P1-4：金丝雀观测窗内越界的自动回滚从 canary 态发起（观测窗内参数
        已应用，回滚是恢复安全态）；``reason`` 必写进 canaryConclusion，
        事故复盘据此归因（§3.9：回滚必须留痕 rolledBackTo + 原因）。
        """
        with self._lock:
            gen = self._require(generationNo)
            target = _requireTransition(gen.status, "markRolledBack")
            if int(restoredTo) not in self._generations:
                raise ValueError(f"回滚目标世代 {restoredTo} 不存在于账本")
            if int(restoredTo) == gen.generationNo:
                raise ValueError("回滚目标不能是当前世代自身")
            base = gen.deployment if gen.deployment is not None else DeploymentRef()
            conclusion = base.canaryConclusion
            if str(reason or "").strip():
                conclusion = (
                    f"{conclusion}；{reason.strip()}" if conclusion else reason.strip()
                )
            gen.deployment = replace(
                base, rolledBackTo=int(restoredTo), canaryConclusion=conclusion
            )
            gen.status = target
            self._persist()

    def annotateCanaryWindow(
        self,
        generationNo: int,
        startedAtIso: str,
        windowSeconds: Optional[float] = None,
        snapshot: Optional[Dict[str, Any]] = None,
    ) -> None:
        """记录金丝雀观测窗起点（canary 态内的部署注记，不改状态机落定态）。

        窗口起点随世代落盘：观测中的代在晋升/回滚结算时能对出"观测了多久"。
        P0-③ 断点续跑：窗长与**应用前参数快照**一并落盘——重启后观测窗据此
        重挂，自动回滚据此恢复安全态。非 canary 态调用即点名拒绝——窗口起点
        只属于"参数已应用、观测中"的代。
        """
        with self._lock:
            gen = self._require(generationNo)
            if gen.status != GenerationStatus.CANARY.value:
                raise GenerationTransitionError(
                    f"观测窗起点只能在 canary 态记录，当前状态 {gen.status}"
                )
            base = gen.deployment if gen.deployment is not None else DeploymentRef()
            gen.deployment = replace(
                base,
                canaryStartedAt=str(startedAtIso or ""),
                canaryWindowSeconds=(
                    float(windowSeconds)
                    if windowSeconds is not None
                    else base.canaryWindowSeconds
                ),
                canarySnapshot=(
                    dict(snapshot) if snapshot is not None else base.canarySnapshot
                ),
            )
            self._persist()

    def annotateAttemptOutcome(
        self,
        generationNo: int,
        changeIndex: int,
        outcome: Dict[str, Any],
    ) -> EvolutionGeneration:
        """实测回写注记（A1 载体，A2 在应用段结算点调用）——不改状态机落定态。

        对账闭环的回写半边：对第 ``changeIndex`` 条 change 写
        ``observedOutcome``。纪律：
        - **任何状态可注**（含 rejected/rolledBack 终态）——被拒编辑的预测
          结局同样要对账（对账完整性），故不进 ``_ACTION_TRANSITIONS``；
        - **键集白名单**（``_OBSERVED_OUTCOME_KEYS``）：未知键点名拒绝，
          防注记面演化成第二写入通道；
        - **幂等最后写胜**：同键重注以最后一次为准，不同键合并——同代同位
          重复结算不炸账；
        - 值允许 None（如逐任务读数缺席时 ``hitRate=None``，三态纪律：没测到
          不冒充测过）。
        """
        unknown = sorted(
            str(k) for k in dict(outcome) if str(k) not in _OBSERVED_OUTCOME_KEYS
        )
        if unknown:
            raise ValueError(
                f"observedOutcome 未知键 {unknown}，只接受 "
                f"{sorted(_OBSERVED_OUTCOME_KEYS)}（注记面不是第二写入通道）"
            )
        with self._lock:
            gen = self._require(generationNo)
            changes = list(gen.changes)
            if not (0 <= int(changeIndex) < len(changes)):
                raise ValueError(
                    f"changeIndex {changeIndex} 越界：本代共 {len(changes)} 条 change"
                )
            base = changes[int(changeIndex)]
            merged = dict(base.observedOutcome)
            merged.update(dict(outcome))
            changes[int(changeIndex)] = replace(base, observedOutcome=merged)
            gen.changes = changes
            self._persist()
            return gen

    # ── 内部 ──────────────────────────────────────────────────

    def _markRejectedLocked(self, gen: EvolutionGeneration, reason: str) -> None:
        """拒绝落账（锁内）；decision 与 status 一并落，留档可归因。"""
        target = _requireTransition(gen.status, "markRejected")
        gen.decision = DecisionRef(kind="rejected", reason=reason)
        gen.status = target
        self._persist()

    def _require(self, generationNo: int) -> EvolutionGeneration:
        gen = self._generations.get(int(generationNo))
        if gen is None:
            raise KeyError(f"世代 {generationNo} 不存在于账本")
        return gen

    def _nextNo(self) -> int:
        return max(self._generations, default=0) + 1

    def _persist(self) -> None:
        """原子落盘（tmp + os.replace）；未配置路径时零 IO。失败告警不抛。"""
        if self._statePath is None:
            return
        payload = {
            "version": _PAYLOAD_VERSION,
            "generations": [
                self._generations[no].to_dict() for no in sorted(self._generations)
            ],
        }
        try:
            tmp = self._statePath.with_suffix(self._statePath.suffix + ".tmp")
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, self._statePath)
        except OSError as exc:
            logger.warning(
                "世代账本落盘失败(%s): %s", self._statePath, exc
            )

    def _load(self) -> None:
        """启动读回；文件缺失/损坏/结构不符一律回退空态，不阻断进程。"""
        if self._statePath is None or not self._statePath.exists():
            return
        try:
            raw = json.loads(self._statePath.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("世代账本落盘结构不是对象")
            for item in raw.get("generations", []):
                gen = EvolutionGeneration.from_dict(item)
                self._generations[gen.generationNo] = gen
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning(
                "世代账本落盘文件损坏，回退空态不阻断: %s (%s)", self._statePath, exc
            )
            self._generations.clear()
