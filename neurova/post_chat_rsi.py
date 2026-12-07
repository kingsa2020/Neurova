# -*- coding: utf-8 -*-
"""PostChat RSI 迭代与技能合并计划存取。"""

import asyncio
import sys
import time
from typing import Any, Dict, Optional

from neurova.cognitive_layers.turn_pacing import rsiBackoffEveryTurns as _rsi_backoff_every_turns
from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus
from neurova.skills.library_service import agentLibrary

logger = get_logger(__name__)
_DEFAULT_AGENT_LIBRARY = agentLibrary


def _rsiBackoffEveryTurns() -> int:
    facade = sys.modules.get("neurova.post_chat_pipeline")
    resolver = getattr(facade, "_rsi_backoff_every_turns", None)
    if resolver is not None and resolver is not _rsi_backoff_every_turns:
        return resolver()
    return _rsi_backoff_every_turns()


def _agentLibrary(agent_id: str):
    facade = sys.modules.get("neurova.post_chat_pipeline")
    factory = getattr(facade, "agentLibrary", None)
    if factory is not None and factory is not _DEFAULT_AGENT_LIBRARY:
        return factory(agent_id)
    return agentLibrary(agent_id)


def _consolidation_plan_store(skills_dir):
    """合并计划落盘仓（同一 agent 目录）。计划是**待审批件**，非技能库改动。"""
    from neurova.evolution.skill_consolidator import ConsolidationPlanStore

    return ConsolidationPlanStore(skills_dir)


class PostChatRsiMixin:
    async def _step_rsi_iteration(self, save_memory: bool = True) -> Optional[Dict[str, Any]]:
        """Step 11: RSI 迭代（递归自我改进）。

        如果 RSI 编排器可用且应该继续迭代，执行一次 RSI 迭代。

        Returns:
            RSI 迭代结果（如果执行了），否则 None
        """
        step_name = "rsi_iteration"
        start_time = time.time()
        # 评测/只读轮不得进自我改进：这一步会提改进提案、写归因台账、并可能落盘
        # 技能正文——拿试评轮去喂它，等于让评测自己给自己打分（票面 2026-10-09 D3）。
        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, skip RSI iteration",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None
        # 本步内三个消费方（改进落盘的 SkillService、MetaLedger、归因台账）必须用
        # 同一个 agent_id —— 台账按 agent 分库，各算各的会把归因查成 "default"。
        agent_id = str(getattr(getattr(self._agent, "config", None), "agent_id", "") or "default")

        state = await self._runSkillEvolution(agent_id)
        await self._runSkillMaintenance(agent_id, state)
        await self._runCrystallization()
        await self._runMetaCognition()
        return await self._runRsiIteration(step_name, start_time)

    async def _runSkillEvolution(self, agent_id: str) -> Dict[str, Any]:
        """扫描并执行技能改进；返回后续维护可用的局部依赖状态。"""
        # 根因修复: AutoSkillImprover 此前零调用——每轮批量扫描技能使用数据，
        # 对失败率超阈值的技能提出改进提案，并沉淀为反思日志回流上下文。
        # 断点 #3 修复：提案先尝试 apply_improvement 回写技能本体（保守语义：
        # 修订留痕进 config.revisions + 版本递增，不改工具序列），已应用的
        # 提案不再重复刷反思日志；未应用的（registry 不可用等）保持原提案日志。
        # P1-4：NEUROVA_EVOLUTION_QUEUE=1
        # 时改道"入队 + 就地 drain"——作业持久化，崩溃/失败可重试（启动
        # recover_stale 释放租约）；默认关=现状直跑，行为零变化。
        state = {}
        try:
            from neurova.evolution.skill_improver import get_skill_improver
            from neurova.cognitive_layers.meta_cognition_layer.growth_log import (
                ReflectionType as _RealReflectionType,
            )

            improver = get_skill_improver()
            growth_log_manager = self._get_dependency("growth_log_manager")
            skill_registry = getattr(self._agt, "_skill_registry", None)
            state["skill_registry"] = skill_registry
            # 改进落盘最后一米（复审残余点 C）：SkillService 传给 apply_improvement，
            # 应用后 config+version 同步磁盘 manifest——否则改进重启即失
            skill_service = None
            state["skill_service"] = skill_service
            try:
                skill_service = _agentLibrary(agent_id)
            except Exception as svc_err:
                logger.debug("创建 SkillService 失败, 改进仅内存态: %s", svc_err)
            state["skill_service"] = skill_service
            # 判据升级：开启文本进化时走反射式改进——
            # 把真实失败记录喂给 ReflectiveMutator 产出 improved_text；开关关闭/
            # 无正文时内部退回字典建议（零破坏）。
            if skill_registry is not None:
                def skill_text_loader(skill_id, _reg=skill_registry):
                    try:
                        cfg = getattr(_reg.get_skill(skill_id), "config", None) or {}
                        text = str(cfg.get("context_template") or "")
                        return text or None
                    except Exception:
                        return None
            else:
                skill_text_loader = None

            from neurova.evolution.job_queue import queue_enabled

            if not queue_enabled():
                await self._run_skill_evolution_pass(
                    improver=improver,
                    growth_log_manager=growth_log_manager,
                    skill_registry=skill_registry,
                    skill_service=skill_service,
                    skill_text_loader=skill_text_loader,
                    reflection_type=_RealReflectionType,
                    agent_id=agent_id,
                )
            else:
                from neurova.core.turn_context import get_turn_count, get_turn_session_id
                from neurova.evolution.job_queue import get_evolution_job_queue

                queue = get_evolution_job_queue()
                from neurova.evolution.evolution_settings import evolutionPassIdentity

                _idem = f"sev:{agent_id}:{get_turn_session_id() or 'anon'}#{get_turn_count()}"
                queue.enqueue(
                    "skill_evolution_pass",
                    {"agent_id": agent_id, "identity": evolutionPassIdentity(agent_id)},
                    idempotency_key=_idem,
                )
                from neurova.evolution.evolution_settings import (
                    evolutionJobIdentityRejected,
                )

                async def consumeEvolutionJob(job):
                    payload = job.get("payload") or {}
                    if evolutionJobIdentityRejected(payload, agent_id):
                        logger.info("技能进化作业身份已变化，拒绝旧作业: %s", job["id"])
                        return {"rejected": "identity_changed"}
                    await self._run_skill_evolution_pass(
                        improver=improver,
                        growth_log_manager=growth_log_manager,
                        skill_registry=skill_registry,
                        skill_service=skill_service,
                        skill_text_loader=skill_text_loader,
                        reflection_type=_RealReflectionType,
                        agent_id=agent_id,
                    )
                    return None

                await queue.drainAsync(
                    f"postchat-{id(self)}", consumeEvolutionJob, max_jobs=3
                )
        except Exception as e:
            logger.debug("技能改进提案扫描跳过: %s", e)

        return state

    async def _runSkillMaintenance(self, agent_id: str, state: Dict[str, Any]) -> None:
        """按原顺序执行经验维护、合并计划、生命周期扫描与增益剪枝。"""
        # 经验-定义分离维护：未合并 applied 记录攒够阈值
        # → 定期重建技能定义（先归档可回滚）；使用统计圈淘汰候选（自动禁用
        # 默认关，治理设置 skill_auto_retire_enabled 打开才执行）。
        try:
            from neurova.evolution.skill_experience import run_skill_experience_maintenance
            skill_registry = state["skill_registry"]
            skill_service = state["skill_service"]

            # 归因教训源：MetaLedger 的活跃工具级教训（SelfModelEngine 产出）
            _meta_ledger = None
            try:
                from neurova.cognitive_layers.meta_cognition_layer.ledger import get_meta_ledger

                _meta_ledger = get_meta_ledger(agent_id)
            except Exception as ledger_err:
                logger.debug("MetaLedger 获取失败，归因跳过: %s", ledger_err)

            _mtn = run_skill_experience_maintenance(
                registry=skill_registry, skill_service=skill_service,
                ledger=_meta_ledger, agent_id=agent_id,
            )
            if _mtn.get("attributed") or _mtn.get("rebuilt") or _mtn.get("retired") or _mtn.get("retire_candidates"):
                logger.info(
                    "🔧 技能经验维护: attributed=%s rebuilt=%s retired=%s retire_candidates=%s",
                    len(_mtn.get("attributed") or []),
                    _mtn.get("rebuilt"),
                    _mtn.get("retired"),
                    _mtn.get("retire_candidates"),
                )
        except Exception as mtn_err:
            logger.debug("技能经验维护跳过: %s", mtn_err)

        # 重复技能合并计划（P1-2 接线）：结构身份簇 + umbrella 质量选取。
        # 治理模式（2026-10-07 规则修订，见
        # docs/08-research/reference_t_vs_neurova_skill_consolidation_2026-10-07.md §0）：
        # 计划落仓后过**全自动 commit gate**（确定性召回预检+结构身份门槛，
        # fail-closed：任一检不过仍留人工审批面）；开关
        # consolidation_auto_commit_enabled 默认开，关=回退纯人工审批。
        try:
            from neurova.evolution.skill_consolidator import (
                consolidation_semantic_plans_enabled,
                maybe_auto_commit,
                plan_from_service,
            )
            from neurova.skills.skill_service import SkillService as _CSvc

            _c_svc = _CSvc(agent_id=str(getattr(self._agt.config, "agent_id", "default") or "default"))
            _c_plans = plan_from_service(_c_svc)
            _claimed = {m for p in _c_plans for m in ([p.umbrella] + list(p.absorbed))}
            if _c_plans:
                _store = _consolidation_plan_store(_c_svc.skills_dir)
                _store.upsert([p.to_dict() for p in _c_plans])
                logger.info("🧩 技能合并计划: %d 簇（待审批）", len(_c_plans))
                _auto = maybe_auto_commit(_c_svc, _store, _store.load())
                if _auto:
                    logger.info(
                        "🤖 整合自动 commit gate: %s",
                        [(a["umbrella"], a["decision"]) for a in _auto],
                    )
            # P3 语义族第二计划源：只对结构计划未认领的成员聚"同目的、异序列"
            # 族（嵌入余弦，零 LLM，引擎不可用诚实降级）；basis=semantic 永不
            # 自动提交，只进人工审批面。开关 consolidation_semantic_plans_enabled
            # 默认开，关=只跑结构族源。
            if consolidation_semantic_plans_enabled():
                from neurova.evolution.skill_consolidator import plan_from_semantics

                _s_plans = plan_from_semantics(_c_svc, exclude=_claimed)
                if _s_plans:
                    _store = _consolidation_plan_store(_c_svc.skills_dir)
                    _store.upsert([p.to_dict() for p in _s_plans])
                    logger.info("🧩 语义族合并计划: %d 簇（仅人工审批）", len(_s_plans))
        except Exception as _ce:
            logger.debug("技能合并计划生成跳过: %s", _ce)

        # 技能生命周期扫描：确定性、零 LLM，
        # active→stale(14d)→archived(30d)；首次 seed 不动库；间隔自持
        # （.lifecycle_state.json），不借本步 RSI 成本闸——同下方法内
        # 结晶裁决的接线教训。设置文件 lifecycle_sweep=false 可关。
        try:
            from neurova.evolution.evolution_settings import load_settings
            from neurova.evolution.skill_lifecycle import run_sweep_if_due
            from neurova.skills.skill_service import SkillService as _Svc

            _evo_settings = load_settings()
            if _evo_settings.lifecycle_sweep:
                agent_id = getattr(self._agt.config, "agent_id", "default")
                _svc = _Svc(agent_id=agent_id)
                run_sweep_if_due(
                    _svc, _svc.skills_dir,
                    interval_hours=_evo_settings.lifecycle_interval_hours,
                )
        except Exception as lc_err:
            logger.debug("技能生命周期扫描跳过: %s", lc_err)

        # P1-6 增益维度剪枝提案：编辑历史连续被拒 × 零正贡献 × 未受保护
        # 三证合取才产退役计划——只产提案入既有待审仓，绝不自动执行
        # （审批面在 skill_pool_api 的 consolidation 计划通道）。
        try:
            from neurova.evolution.evolution_settings import load_settings as _load_prune_settings
            from neurova.evolution.evolution_yield_prune import (
                propose_evolution_prune_candidates,
            )
            from neurova.evolution.eval.service import SkillEvolutionService as _PruneEvoSvc
            from neurova.evolution.skill_consolidator import ConsolidationPlanStore
            from neurova.evolution.skill_experience import get_skill_experience_store
            from neurova.skills.skill_service import SkillService as _PruneSvc

            _prune_settings = _load_prune_settings()
            if _prune_settings.lifecycle_sweep:
                _prune_agent_id = getattr(self._agt.config, "agent_id", "default")
                _prune_svc = _PruneSvc(agent_id=_prune_agent_id)
                _prune_exp = get_skill_experience_store()

                def _prune_usage(skill_id: str) -> dict:
                    return _prune_exp.get_usage(skill_id)

                def _prune_protected(skill_id: str) -> bool:
                    try:
                        info = _prune_svc.get_skill_info(skill_id) or {}
                        usage = info.get("usage") or {}
                        if usage.get("pinned"):
                            return True
                        config = (info.get("manifest") or {}).get("config") or {}
                        return bool(config.get("pinned"))
                    except Exception:  # noqa: BLE001 - 查不清视为受保护
                        return True

                _prune_plans = propose_evolution_prune_candidates(
                    ledger=_PruneEvoSvc(_prune_agent_id).ledger,
                    usage_fn=_prune_usage,
                    is_protected_fn=_prune_protected,
                    plan_store=ConsolidationPlanStore(_prune_svc.skills_dir),
                )
                if _prune_plans:
                    logger.info(
                        "增益剪枝提案: %d 条待审（%s）",
                        len(_prune_plans),
                        ",".join(p["umbrella"] for p in _prune_plans[:5]),
                    )
        except Exception as prune_err:
            logger.debug("增益剪枝提案跳过: %s", prune_err)

    async def _runCrystallization(self) -> None:
        """按原顺序挂载泄漏闸、裁决候选并执行结晶模式冷处理。"""
        # 结晶候选 LLM 裁决：规则预筛过的候选在此
        # 批量做可复用性裁决——仅当有待审候选时才消耗一次 LLM 调用（天然
        # 低频）；LLM 不可用时候选留队等下轮（48h 超龄自动放行，不丢数据）。
        # 注意：不挂在 _step_extract_conversation_rules——该步有 LLM 成本闸
        # 默认关，挂在那里裁决在默认配置下永不运行（复核抓出的断点）。
        # P1-1（2026-10-07）：结晶入库泄漏闸随复盘通道幂等挂载（agent_id 在
        # 手，语料工件在 eval_corpus）——候选入库前按评测题面做确定性求交，
        # 题干/判据原文不得经结晶回流污染后续评测。判定逻辑在 evolution 层，
        # 经注入进入结晶器，层序不倒置。
        try:
            _gate_agent = str(getattr(getattr(self._agt, "config", None),
                                      "agent_id", "") or "default")
            _gate_crystallizer = getattr(self._agt, "crystallizer", None)
            if _gate_crystallizer is not None:
                from neurova.evolution.eval.eval_corpus import (
                    attach_crystallization_leak_gate,
                )

                attach_crystallization_leak_gate(_gate_crystallizer, _gate_agent)
        except Exception as _gate_err:
            logger.debug("结晶入库闸挂载失败（本次不过闸）: %s", _gate_err)

        try:
            _crystallizer = getattr(self._agt, "crystallizer", None)
            if (
                _crystallizer is not None
                and hasattr(_crystallizer, "review_pending_with_llm")
                and _crystallizer.list_pending()
            ):
                _llm_client = self._get_dependency("llm_client")
                if _llm_client:
                    _crystallizer.set_llm_judge(_llm_client)  # 幂等：注入后闸分流生效
                    _review = await _crystallizer.review_pending_with_llm()
                    if _review.get("reviewed"):
                        logger.info(
                            "🧊 结晶候选 LLM 裁决: approved=%s rejected=%s 留队=%s",
                            _review.get("approved"),
                            _review.get("rejected"),
                            _review.get("skipped"),
                        )
        except Exception as _ce:
            logger.debug("结晶候选裁决失败（候选留队）: %s", _ce)

        # 工单 017：结晶模式冷处理（闲置超期 ⇒ 降温 ⇒ 退出注入池）。与候选裁决同通道
        # 低频跑（每 50 轮一次），不逐轮扫库；淘汰路径必须有写入方，否则只是文档。
        try:
            _crystallizer = getattr(self._agt, "crystallizer", None)
            _turns = getattr(self._agt, "turn_count", 0)
            if (
                _crystallizer is not None
                and hasattr(_crystallizer, "reap_stale_patterns")
                and isinstance(_turns, int)
                and _turns > 0
                and _turns % 50 == 0
            ):
                _reaped = _crystallizer.reap_stale_patterns()
                if _reaped.get("decayed"):
                    logger.info("🧊 结晶模式冷处理: 降温 %s 条", _reaped["decayed"])
        except Exception as _reap_error:
            logger.debug("结晶模式冷处理失败（不阻断）: %s", _reap_error)

    async def _runMetaCognition(self) -> None:
        """按原边界更新认知负荷、联想线索与自模型反思。"""
        # 根因修复: MetaCognition 认知负荷模块此前零调用——每轮用真实轮次指标
        # （工具步数/错误率/耗时/记忆规模）更新认知状态；低负荷且到达轮次间隔时
        # 触发记忆巩固（认知负荷 → 睡眠整理 闭环；高负荷不整合是模块自身契约）
        try:
            from neurova.cognitive_layers.memory_layer.meta_cognition import get_meta_cognition

            agent_id = str(getattr(getattr(self._agent, "config", None), "agent_id", "default") or "default")
            meta = get_meta_cognition(agent_id)

            results = list(self._step_results)
            total_steps = len(results)
            failed_steps = sum(
                1 for r in results if getattr(getattr(r, "status", None), "value", "") == "failed"
            )
            tool_steps = sum(1 for r in results if "tool" in str(getattr(r, "step_name", "")))
            response_ms = sum(float(getattr(r, "duration_ms", 0.0) or 0.0) for r in results)

            memory_count = 0
            memory_manager = self._get_dependency("memory_manager")
            if memory_manager is not None and hasattr(memory_manager, "get_memory_count"):
                memory_count = memory_manager.get_memory_count()

            meta.update_state(
                active_tasks=tool_steps,
                memory_usage=min(1.0, memory_count / 5000.0),
                response_time_ms=response_ms,
                error_rate=(failed_steps / total_steps) if total_steps else 0.0,
                metadata={"turn_steps": total_steps},
            )

            turn_count = int(getattr(self._agent, "turn_count", 0) or 0)
            if turn_count > 0 and turn_count % 10 == 0 and meta.should_consolidate():
                idle_tracker = getattr(self._agent, "idle_tracker", None)
                trigger = getattr(idle_tracker, "trigger_consolidation", None)
                if trigger:
                    consolidation_result = trigger()
                    logger.info(
                        "🧠 低负荷窗口触发记忆巩固: %s",
                        "完成" if consolidation_result else "依赖缺失",
                    )

            # 联想线索生成（批 C-2，用户裁丙：段落级批量、不设每轮调用上限）。
            # 两条硬约束：① 必须走后台派发——一次模型调用是十秒级，压在用户关键路径
            # 上就等于把记忆改造做成了延迟回归；② 模型客户端只经 `_get_dependency`
            # 这个单点取，缺依赖就整步跳过并留读数，不在这里自己 new 一条（那是第二份
            # 口径，且会成长「测试里自洽、生产上没人递客户端」的孤岛——§6-381 里
            # proactive_question_manager 恒 None 那条就是这个形态）。
            if turn_count > 0 and turn_count % 10 == 0 and memory_manager is not None:
                _cueClient = self._get_dependency("llm_client")
                if _cueClient and hasattr(memory_manager, "generateModelAssociationCues"):

                    async def _generateAssociationCues():
                        readout = await memory_manager.generateModelAssociationCues(
                            client=_cueClient
                        )
                        if readout.get("scanned"):
                            logger.info(
                                "🧠 联想线索生成: 扫描=%s 调用=%s 写入=%s 泛词挡下=%s "
                                "失败=%s 超时=%s",
                                readout.get("scanned"),
                                readout.get("calls"),
                                readout.get("written"),
                                readout.get("droppedGeneric"),
                                readout.get("failed"),
                                readout.get("timedOut"),
                            )
                        return readout

                    self._spawn_background(
                        "association_cue_generation", _generateAssociationCues()
                    )

            # V3 自模型：反思门控触发（洞察编译器，全确定性零 LLM；教训落台账）。
            # 到点判定收口在 engine.reflect_due（轮次门＋事件量门并联）——轮次计数
            # 是进程内存态、重启清零，单靠它等于事件账本厚的 agent 在频繁重启下
            # 永不编译（kai 71 条事件零次反思的根因，2026-11-12 诊断）。
            # P2-11（全库断点审计 2026-11-12）：外层 turn_count > 0 外壳摘除——
            # reflect_due 内部已含轮次门，外壳使"重启后首轮带 20+ 未编译事件"
            # 恰好被事件量门挡在一轮之外。
            try:
                from neurova.cognitive_layers.meta_cognition_layer.self_model import (
                    get_self_model_engine,
                )

                engine = get_self_model_engine(agent_id)
                if engine.reflect_due(turn_count):
                    report = engine.reflect(trigger="periodic_turn")
                    if report.get("lessons"):
                        logger.info(
                            "🪞 自模型反思产出 %d 条洞察: %s",
                            len(report["lessons"]),
                            report.get("summary", "")[:80],
                        )
            except Exception as re_err:
                logger.debug("自模型反思触发跳过: %s", re_err)
        except Exception as e:
            logger.debug("认知负荷监控跳过: %s", e)

    async def _runRsiIteration(self, step_name: str, start_time: float) -> Optional[Dict[str, Any]]:
        """按原异常与返回边界执行 RSI 编排器迭代。"""
        rsi = self._get_dependency("rsi_orchestrator")
        if not rsi:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="rsi_orchestrator not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None

        try:
            # 工单 008：派发层不再把 should_continue()==False 当作"本进程内永不进化"。
            # 原实现在此直接 SKIPPED，而收敛结论只对其依据的那份证据有效 ——
            # 参数会漂、代码会变，永久跳过等于进化一次性终止。
            # 现在按 cadence 决定频率：run 每轮跑；backoff（已收敛 / 评测集度量失明）
            # 降频巡检 —— 度量失明尤其不能停，它意味着测量坏了，需要持续被暴露。
            from neurova.core.turn_context import get_turn_count as _turn_count

            cadence = rsi.iteration_cadence()
            turn = _turn_count()
            backoff_every = _rsiBackoffEveryTurns()
            due = cadence.mode != "backoff" or turn % backoff_every == 0

            if due:
                # A-13: run_iteration 含 SQLite 读写/参数寻优（同步重活），
                # 直接在事件循环内调用会卡死所有并发请求——移到工作线程。
                # to_thread 原样透传返回值与异常，外层 try/except 语义不变。
                result = await asyncio.to_thread(rsi.run_iteration)
                # convergence 是 dict；历史写法 result.get("convergence", {}).get("status")
                # 在 convergence 非 dict 时会炸，统一走摘要模块的取值口径。
                from neurova.evolution.rsi.result_summary import (
                    convergence_status,
                    record_rsi_summary,
                )

                status = convergence_status(result)
                logger.info("RSI 迭代完成: %s", status)
                # 真接线（Issue #55 后续）：把这次迭代压成响应面摘要落库——
                # 本步骤在后台 task 里跑，结果赶不上本轮响应组装，故由
                # process() 取"最近一次已完成摘要"随 ctx.result["rsi"] 返回。
                try:
                    from neurova.core.turn_context import get_turn_count, get_turn_session_id

                    record_rsi_summary(
                        getattr(getattr(self._agt, "config", None), "agent_id", None),
                        get_turn_session_id() or getattr(self._agt, "session_id", None),
                        result,
                        turn=get_turn_count(),
                    )
                except Exception as _sum_err:  # noqa: BLE001 - 摘要落库失败不影响迭代本身
                    logger.debug("RSI 摘要记录跳过: %s", _sum_err)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"RSI iteration completed: {status}",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"convergence_status": status},
                    )
                )
                return result
            else:
                # SKIPPED 不是"不再进化"，是本轮不跑：必须说清依据哪个判据、什么读数
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message=(
                            f"RSI 降频巡检（判据 {cadence.basis}：{cadence.evidence}；"
                            f"每 {backoff_every} 轮跑一次，当前轮次 {turn} 不在窗口）"
                        ),
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"cadence": cadence.mode, "basis": cadence.basis,
                              "evidence": cadence.evidence, "turn": turn,
                              "backoff_every": backoff_every},
                    )
                )
        except Exception as e:
            logger.warning("Step 11 RSI 迭代失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

        return None
