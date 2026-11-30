"""装配工厂 — 把判分/变异/约束闸/回归门接成可用的进化 runner。

调用方一行即可获得完整闭环:
    runner = make_skill_evolution_runner()
    result = await runner.run(baseline_text=..., artifact_type="skill", dataset=ds)
    if not result.rejected: 提案(result.deployed_text)

总开关:NEUROVA_TEXT_EVOLUTION(默认关)——关闭时返回 None,调用方
走既有路径(skill_improver 字典建议)。这是"进化产物默认待审"C10 哲学
在装配层的体现。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Optional

from neurova.core.logger import get_logger
from neurova.evolution.eval.config import EvolutionConfig, text_evolution_enabled

if TYPE_CHECKING:  # 仅类型检查期：runner 保持函数内懒加载（装配体重、总开关默认关）
    from neurova.evolution.eval.runner import SkillEvolutionRunner

logger = get_logger(__name__)


def make_problem_history_source(agentId: Any) -> Optional[Callable[[], Any]]:
    """B2 证据源闭包（装配单点）：本 agent 世代账本现算 ``(ownerAgentId,
    generations)``。

    证据源只取**当前 agent 自己**的世代账本（A0 per-agent 分文件 +
    B1 构造过滤双保险，透传不换源）；账本缺席（设置关/归属缺失/文件不存在）
    返回 None = 诚实缺席，不注入。``agentId`` 为空时直接返回 None 闭包
    （归属是隔离硬门，无归属不产投影）。
    """
    owner = str(agentId or "").strip()

    def _source() -> Optional[tuple]:
        if not owner:
            return None
        try:
            from neurova.evolution.rsi.generation_ledger import (
                GenerationLedger,
                resolveGenerationsPersistencePath,
            )

            path = resolveGenerationsPersistencePath(agentId=owner)
            if path is None or not path.exists():
                return None
            return (owner, GenerationLedger(statePath=path).listAll())
        except OSError as exc:  # 磁盘问题按台账惯例 fail-soft（点名原因留痕）
            logger.debug("问题投影源读取失败(忽略): %s", exc)
            return None

    return _source


def make_skill_evolution_runner(
    config: Optional[EvolutionConfig] = None,
    *,
    agent: Any = None,
    bench_gate: Optional[Any] = None,
    with_constraints: bool = True,
    judge: Optional[Any] = None,
    llm_call: Optional[Any] = None,
    mutate: Optional[Any] = None,
    ledger: Optional[Any] = None,
    problem_history_source: Optional[Callable[[], Any]] = None,
) -> Optional["SkillEvolutionRunner"]:
    """装配默认 runner;总开关关闭时返回 None(调用方走既有路径)。

    judge/llm_call:默认走 llm_router;测试可注入假判分器/假 LLM 通道。
    mutate:注入即替换 ReflectiveMutator(默认 None → runner 内自建)。
    bench_gate 缺省时接 RSI eval_harness 门(见 bench_gate.py 的诚实边界)。
    ledger:P1-4 编辑历史台账(None = 不记账不回喂)。
    """
    if not text_evolution_enabled():
        logger.debug("NEUROVA_TEXT_EVOLUTION 未开启, 不装配文本进化 runner")
        return None
    from neurova.evolution.eval.constraints import ConstraintValidator
    from neurova.evolution.eval.fitness import LLMJudge
    from neurova.evolution.eval.leak_critic import LeakCritic
    from neurova.evolution.eval.runner import SkillEvolutionRunner

    cfg = config or EvolutionConfig()
    if bench_gate is None:
        try:
            from neurova.evolution.eval.bench_gate import make_eval_harness_gate

            bench_gate = make_eval_harness_gate()
        except Exception as e:  # noqa: BLE001 - 门不可用不阻断装配(runner 里再兜底)
            logger.debug("eval_harness 门装配失败, 进化运行不带基准门: %s", e)
            bench_gate = None
    return SkillEvolutionRunner(
        cfg,
        judge=judge if judge is not None else LLMJudge(cfg, llm_call=llm_call),
        agent=agent,
        mutate=mutate,
        bench_gate=bench_gate,
        constraints=ConstraintValidator(cfg) if with_constraints else None,
        # P0-3 泄漏审查：确定性预检恒开，LLM 层按配置（默认关）。
        leak_critic=LeakCritic(llm_review=cfg.leak_llm_review, llm_call=llm_call,
                               model=cfg.optimizer_model),
        # P1-4 编辑历史台账
        ledger=ledger,
        # B2 同问题历史尝试投影源（None = 不注入，行为与旧版一致）
        problem_history_source=problem_history_source,
    )
