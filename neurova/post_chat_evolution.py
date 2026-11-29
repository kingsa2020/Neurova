# -*- coding: utf-8 -*-
"""PostChat 工具进化与技能进化单路径。"""

import sys
import time

from neurova.cognitive_layers.turn_pacing import (
    isMetaRetrievalTool as _isMetaRetrievalTool,
    noteRewardGuardSkip as _noteRewardGuardSkip,
)
from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus
from neurova.post_chat_rsi import _agentLibrary

logger = get_logger(__name__)


def _metaRetrievalToolBlocked(tool_name: str) -> bool:
    facade = sys.modules.get("neurova.post_chat_pipeline")
    predicate = getattr(facade, "_isMetaRetrievalTool", None)
    if predicate is not None and predicate is not _isMetaRetrievalTool:
        return predicate(tool_name)
    return _isMetaRetrievalTool(tool_name)


def _noteMetaRewardSkip(tool_name: str, reason: str) -> None:
    facade = sys.modules.get("neurova.post_chat_pipeline")
    recorder = getattr(facade, "_noteRewardGuardSkip", None)
    if recorder is not None and recorder is not _noteRewardGuardSkip:
        recorder(tool_name, reason)
        return
    _noteRewardGuardSkip(tool_name, reason)


async def run_skill_evolution_pass(
    *,
    improver,
    growth_log_manager,
    skill_registry,
    skill_service,
    skill_text_loader,
    reflection_type,
    agent_id: str = "",
):
    """技能进化一轮：字典提案回写 + 单一 service 文本进化。

    从 _step_rsi_iteration 抽出（P1-4 队列化改造）：队列关闭时 post_chat 直调，
    队列开启时作为作业 handler 的 body——两条路径共用同一实现，无第二套。
    返回已处理的字典提案数。

    LLM 文本进化只有 `SkillEvolutionService` 一条路径：有 golden 数据集才跑，
    过门才产提案；`auto_apply_skill_evolution` 为真时过门即应用，否则留 pending。
    """
    service = None
    if agent_id:
        try:
            from neurova.evolution.eval.service import SkillEvolutionService

            service = SkillEvolutionService(agent_id)
        except Exception as svc_err:  # noqa: BLE001 - service 不可用不阻断字典提案
            logger.debug("技能文本进化 service 不可用: %s", svc_err)
    proposals = await improver.propose_pending_improvements_async()
    handled = 0
    pending_skill_ids: set[str] = set()
    if service is not None:
        try:
            pending_skill_ids = {
                str(p.get("skill_id") or "") for p in service.list_proposals("pending")
            }
        except Exception as pending_err:  # noqa: BLE001
            logger.debug("待审提案读取失败: %s", pending_err)
    evolved = 0
    for proposal in proposals[:3]:
        applied = False
        if skill_registry is not None:
            applied = improver.apply_improvement(
                proposal, skill_registry, skill_service=skill_service
            )
        if applied:
            logger.info(
                "🔧 技能改进已应用: %s (%s)",
                proposal.skill_id,
                proposal.description or "",
            )
            handled += 1
        else:
            logger.info("🔧 技能改进提案: %s - %s", proposal.skill_id, (proposal.description or "")[:50])
            if growth_log_manager:
                try:
                    await growth_log_manager.generate_log(
                        type=reflection_type.IMPROVEMENT,
                        title=f"技能改进提案: {proposal.skill_id}",
                        content=proposal.description or proposal.reason,
                        insights=[proposal.reason] if proposal.reason else [],
                        confidence=min(1.0, max(0.0, float(proposal.expected_impact or 0.5))),
                    )
                except Exception as pe:
                    logger.debug("改进提案写入反思日志失败: %s", pe)

        if service is None or skill_registry is None or evolved >= 1:
            continue
        try:
            from neurova.evolution.eval.config import text_evolution_enabled

            if not text_evolution_enabled():
                continue
        except Exception:  # noqa: BLE001 - 开关不可读按关闭处理
            continue
        skill_id = str(getattr(proposal, "skill_id", "") or "")
        if not skill_id or skill_id in pending_skill_ids:
            continue
        baseline = skill_text_loader(skill_id) if skill_text_loader else None
        if not baseline:
            continue
        try:
            dataset = await service.build_dataset(skill_id, baseline, source="golden")
        except Exception as ds_err:  # noqa: BLE001
            logger.debug("技能 golden 数据集读取失败 %s: %s", skill_id, ds_err)
            continue
        if dataset is None:
            logger.debug("技能无 golden 数据集，跳过文本进化: %s", skill_id)
            continue
        extra_failures: list = []
        try:
            from neurova.evolution.skill_evidence import failureJudgeFailures

            extra_failures = failureJudgeFailures(
                improver.get_usage_history(skill_id), limit=5
            )
        except Exception as evidence_err:  # noqa: BLE001 - 证据装载失败不阻断进化
            logger.debug("失败证据装载失败 %s: %s", skill_id, evidence_err)
        domain_harnesses: list = []
        try:
            library = _agentLibrary(agent_id)
            domain_harnesses = library.listDomainHarnesses(
                library.skillDomain(skill_id), limit=5, exclude_skill_id=skill_id
            )
        except Exception as library_err:  # noqa: BLE001 - 域库不可读不阻断进化
            logger.debug("同域 harness 读取失败 %s: %s", skill_id, library_err)
        try:
            result, evo_proposal = await service.evolve(
                skill_id=skill_id,
                skill_text=baseline,
                dataset=dataset,
                iterations=1,
                artifact_type="skill",
                extra_failures=extra_failures,
                domain_harnesses=domain_harnesses,
            )
        except Exception as evo_err:  # noqa: BLE001 - 单技能失败不拖垮本轮
            logger.warning("技能文本进化失败 %s: %s", skill_id, evo_err)
            continue
        evolved += 1
        if evo_proposal is None:
            logger.info(
                "技能文本进化未过门: %s (%s)",
                skill_id,
                getattr(result, "reject_reason", ""),
            )
            continue
        try:
            from neurova.evolution.evolution_settings import (
                auto_apply_skill_evolution_enabled,
            )

            auto_apply = auto_apply_skill_evolution_enabled()
        except Exception:  # noqa: BLE001 - 开关不可读按关闭处理
            auto_apply = False
        if auto_apply and getattr(evo_proposal, "requires_manual_review", False):
            logger.info(
                "技能文本进化提案需人工复核（judge 回退），不自动应用: %s",
                evo_proposal.proposal_id,
            )
            auto_apply = False
        if auto_apply:
            ok = service.decide(
                evo_proposal.proposal_id,
                approve=True,
                registry=skill_registry,
                approver="auto:evolution",
            )
            logger.info("技能文本进化自动应用: %s (%s)", skill_id, "ok" if ok else "failed")
        else:
            logger.info(
                "技能文本进化提案待审批: %s (%s)", skill_id, evo_proposal.proposal_id
            )
    return handled


class PostChatEvolutionMixin:
    async def _step_p0_post_processing(self, save_memory: bool):
        """P0: 执行所有 P0 接线模块的后处理"""
        # Bug #3 fix: save_memory=False 时跳过所有 P0 后处理步骤
        # 原代码无条件执行，导致 save_memory=False 仍触发 evolution/lifecycle 等模块
        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name="p0_post_processing",
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, skip all P0 post-processing",
                )
            )
            return

        await self._step_lifecycle_evaluate()
        await self._step_pattern_mining()
        await self._step_genetic_evolution()
        await self._step_marketplace_publish()

    async def _step_lifecycle_evaluate(self):
        """9.5: 工具生命周期评估"""
        step_name = "lifecycle_evaluate"
        start_time = time.time()

        tool_lifecycle = self._get_dependency("tool_lifecycle")
        if not tool_lifecycle:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="tool_lifecycle not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            lifecycle_report = tool_lifecycle.evaluate()
            evolution = self._get_dependency("evolution")

            if "degraded" in lifecycle_report or "archived" in lifecycle_report:
                logger.info("🔄 工具生命周期评估: %s", lifecycle_report)

            # 对降级/归档的工具应用权重衰减
            # Bug #9 fix: 使用公开的 tool_weights API，而非直接访问 _tool_weights 私有属性
            # 原代码: if evolution and hasattr(evolution, "_tool_weights"):
            # evolution._tool_weights[tool_name].adaptive_multiplier *= factor
            # 修复后: 通过公开 API 操作
            # 融合修复（闭环审计 2026-09-04）：A/B 融合删除 tool_weights.py 后
            # get_tool_entry/record_failure 不存在，两处 hasattr 恒 False 静默
            # no-op；改用融合版公开 API get_weight + update_weight(False)
            tool_weights = getattr(evolution, "tool_weights", None) if evolution else None
            if tool_weights:
                decay = lifecycle_report.get("decay", {})
                if decay:
                    for tool_name, factor in decay.items():
                        # 降级/归档工具视为失败信号，记录真实失败
                        if tool_weights.get_weight(tool_name) is not None:
                            tool_weights.update_weight(tool_name, False)
                    logger.debug("📉 工具权重衰减: %s 个工具", len(decay))

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Lifecycle evaluation completed",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"report": lifecycle_report},
                )
            )
        except Exception as e:
            logger.warning("工具生命周期评估失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_pattern_mining(self):
        """9.6: PatternMiner 序列收集与挖掘"""
        step_name = "pattern_mining"
        start_time = time.time()

        evolution = self._get_dependency("evolution")
        pattern_miner = getattr(evolution, "pattern_miner", None) if evolution else None
        if not pattern_miner:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="pattern_miner not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            tool_messages = self._agt._collect_tool_messages()
            if not tool_messages:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="No tool messages to process",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
                return

            # 构建工具调用序列
            sequence = []
            for tm in tool_messages:
                sequence.append(tm.get("tool_name", "unknown"))

            # 添加序列并挖掘
            # 工单 013：台账只记服务端票据的三态（010 的 `TicketEvidence.ticket`）。
            # 本轮回执不是票据，无票就传 None —— 在这里判空兜底等于给模式自投成功票。
            from neurova.evolution.objective_evidence import resolve_ticket_evidence

            pattern_miner.add_sequence(
                sequence, success=resolve_ticket_evidence(self._agent, tool_messages).ticket)
            patterns = pattern_miner.mine()

            if patterns:
                logger.info("⛏️ PatternMiner 发现 %s 个频繁模式", len(patterns))

            # Historical frequency is not task success; only finish_task feeds skill evidence.

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Pattern mining completed: {len(patterns) if patterns else 0} patterns found",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"patterns_count": len(patterns) if patterns else 0, "sequence_length": len(sequence)},
                )
            )
        except Exception as e:
            logger.warning("PatternMiner 序列收集失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_genetic_evolution(self):
        """9.7: ToolGeneticEngine 种子种群并进化"""
        step_name = "genetic_evolution"
        start_time = time.time()

        evolution = self._get_dependency("evolution")
        if not evolution:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="evolution not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        genetic_engine = getattr(evolution, "genetic_engine", None)
        pattern_miner = getattr(evolution, "pattern_miner", None)
        if not genetic_engine or not pattern_miner:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="genetic_engine or pattern_miner not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            if pattern_miner.sequence_count == 0:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="No sequences to evolve",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
                return

            top_patterns = pattern_miner.get_top_patterns()

            # 从模式构建基因型种子
            from neurova.evolution.genetic_engine import ToolGenotype

            # 工单 013：成功率来自序列台账（010 的服务端票据），删掉 `or 0.5` 兜底。
            # 兜底把"没有证据"洗成"中性票"，而 0.5 在阈值 0.8 下的实际效果是永不注册
            # —— 于是遗传臂的静默被误读成"模式质量差"，看不见真正缺的是证据。
            # 无据一律不播种（无据不投票，与 002/005 同口径）。
            seeded = skipped_unevidenced = 0
            for pattern in top_patterns:
                if isinstance(pattern, dict):
                    seq = pattern.get("tools") or []
                    p_success = pattern.get("success_rate")
                else:
                    seq = getattr(pattern, "tools", [])
                    p_success = getattr(pattern, "success_rate", None)
                if p_success is None:
                    skipped_unevidenced += 1
                    continue
                genotype = ToolGenotype(
                    tool_sequence=seq,
                    success_rate=float(p_success),
                )
                genetic_engine.add_to_population(genotype)
                seeded += 1

            # 执行进化
            new_gen = genetic_engine.evolve()
            logger.info("🧬 ToolGeneticEngine 进化完成: 种群=%s, 新个体=%s", len(genetic_engine.population), len(new_gen))

            # 将进化结果反馈到工具权重
            # 融合修复（闭环审计 2026-09-04）：get_tool_entry 在融合版
            # AdaptiveToolWeights 上不存在，hasattr 恒 False 使遗传高适应度
            # 反哺静默失效；改用公开 API get_weight/update_weight
            tool_weights = getattr(evolution, "tool_weights", None)
            # 元检索反哺禁令（T-06）：纯检索基因型的适应度高只说明"这轮检索
            # 成功"，而检索**结构上没有失败可能** —— 给它记成功票等于按"省事"
            # 计价，`tool_weights.json` 实测把 memory_search 顶到 1.500 上限、
            # 把唯一能解题的 run_code 压到 0.8924。判据：撤掉禁令 ⇒ 上限复现。
            reward_skipped = 0
            for genotype in new_gen:
                if genotype.fitness <= 0.5:
                    continue
                # 逐**工具**过滤，而不是只看整条序列：混合基因型里真正干活的是
                # 执行原语，检索工具只是同轮搭了便车。实测（真种群 40 轮）只按
                # "整条序列全为元检索"过滤时，`['memory_search','file_read']`
                # 这类占多数的混合型照样把 memory_search 抬到 1.500 上限 ——
                # 同一根因的剩余形态，一并修净（教义第 5 条）。
                for tool_name in genotype.tools:
                    if _metaRetrievalToolBlocked(tool_name):
                        _noteMetaRewardSkip(tool_name, "genetic_reward")
                        reward_skipped += 1
                        continue
                    if tool_weights and tool_weights.get_weight(tool_name) is not None:
                        # 高适应度个体的工具应获得权重提升
                        tool_weights.update_weight(tool_name, True)
            if reward_skipped:
                logger.info(
                    "🧬 元检索工具不参与权重反哺: %s 处（检索无失败可能，按省事计价会挤掉执行原语）",
                    reward_skipped,
                )

            # Bug A-6 修复: 将高适应度进化工具注册到 SkillRegistry
            # 之前进化成果只停留在 genetic_engine 内部种群，下次对话时
            # chat_pipeline._check_nl_synthesis 仍因 has_tool=False 触发重复合成
            registered_to_registry = 0
            skill_registry = getattr(self._agt, "_skill_registry", None)
            if skill_registry is not None and hasattr(genetic_engine, "register_to_skill_registry"):
                try:
                    # 断点 #2 修复：与 _step_pattern_mining 的 skill_packer 路径对齐，
                    # 进化技能同步持久化 SkillService（SkillRegistry 纯内存，重启即丢）
                    skill_service = None
                    try:
                        agent_id = getattr(self._agt.config, "agent_id", "default")
                        skill_service = _agentLibrary(agent_id)
                    except Exception as svc_err:
                        logger.warning("创建 SkillService 失败, 进化技能仅写 registry: %s", svc_err)

                    registered_to_registry = genetic_engine.register_to_skill_registry(
                        skill_registry, skill_service=skill_service
                    )
                    if registered_to_registry > 0:
                        logger.info(
                            "🧬 已注册 %s 个进化工具到 SkillRegistry（避免下次对话重复合成）",
                            registered_to_registry,
                        )
                except Exception as reg_err:
                    logger.warning("进化工具注册到 SkillRegistry 失败: %s", reg_err)

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Genetic evolution completed: {len(new_gen)} new individuals, {registered_to_registry} registered to SkillRegistry",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={
                        "population_size": len(genetic_engine.population),
                        "new_individuals": len(new_gen),
                        "registered_to_skill_registry": registered_to_registry,
                        # 工单 013：无据不播种必须可观测 —— 否则"遗传臂没动静"与
                        # "这一轮根本没有客观证据"在观测面上分不开
                        "seeded": seeded,
                        "skipped_unevidenced": skipped_unevidenced,
                    },
                )
            )
        except Exception as e:
            logger.warning("ToolGeneticEngine 进化失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_marketplace_publish(self):
        """9.8: ToolMarketplace 工具发布"""
        step_name = "marketplace_publish"
        start_time = time.time()

        marketplace = self._get_dependency("tool_marketplace")
        if not marketplace:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="tool_marketplace not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            tool_messages = self._agt._collect_tool_messages()
            skill_registry = getattr(self._agt, "_skill_registry", None)
            published_tools = []

            for tm in tool_messages:
                tool_name = tm.get("tool_name", "")
                if not tool_name:
                    continue
                # 内置元工具跳过（T-06 同根第二处）：实测 `auto-tool_search` 被
                # 发布两遍，是零信息增量发布——市场上多一条自己找自己的工具，
                # 使用者却拿它做不了任何新事。
                if _metaRetrievalToolBlocked(tool_name):
                    _noteMetaRewardSkip(tool_name, "marketplace_publish")
                    logger.debug("🏪 跳过发布内置元工具（零信息增量）: %s", tool_name)
                    continue

                # 检查是否已存在
                was_success = tm.get("type", "") == "tool_result" and tm.get("success", False)
                if not was_success:
                    continue

                # 尝试从 skill_registry 获取信息
                skill = None
                # H12 修复: 用 `is not None` 替代 falsy 检查 — 空 registry 不应跳过查询
                if skill_registry is not None:
                    skill = skill_registry.get_skill(tool_name)

                # 构建市场工具
                try:
                    from neurova.tool_layers import MarketplaceTool

                    mkt_tool = MarketplaceTool(
                        tool_id=f"auto-{tool_name}",
                        name=tool_name,
                        description=skill.description if skill else f"auto-registered tool: {tool_name}",
                        # [BUGFIX] 真实 MarketplaceTool dataclass 无 schema/agent_id 字段，
                        # 且 tool_id 为必填位置参数。原实现传入 schema=/agent_id= 会抛
                        # TypeError 被 except 吞掉，导致市场发布静默失败。这里补 tool_id，
                        # 并把 schema/agent_id 作为授权元数据放入 metadata（to_dict 会序列化）。
                        author=self._agt.config.agent_id,
                        metadata={
                            "schema": skill.to_schema() if skill and hasattr(skill, "to_schema") else {},
                            "agent_id": self._agt.config.agent_id,
                            "source": "auto-register",
                        },
                    )
                    marketplace.add_tool(mkt_tool)
                    logger.info("🏪 工具已发布到市场: %s", tool_name)
                    published_tools.append(tool_name)
                except (ImportError, Exception) as e:
                    logger.warning("ToolMarketplace 发布失败: %s", e)

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Published {len(published_tools)} tools to marketplace",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"published_tools": published_tools},
                )
            )
        except Exception as e:
            logger.warning("ToolMarketplace 发布失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
