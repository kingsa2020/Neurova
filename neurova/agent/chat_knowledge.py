# -*- coding: utf-8 -*-
"""ChatPipeline 知识引用、经验检索与知识成本记账。"""
from typing import Any, Dict

from neurova.agent.chat_context import ChatContext
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ChatKnowledgeMixin:
    """知识引用、经验与成本记账行为。"""

    @staticmethod
    def _recordKnowledgeLineage(ctx: Any, result: Any) -> None:
        """把本轮**最终注入**的知识血缘/文档 entry id 带进 ctx.metadata。

        从 `ctx.relevant_memories`（已过作用域过滤）反推，而不是直接信适配器
        返回的候选 metadata；否则被 scope 过滤掉的条目仍会被记为注入。
        """
        memories = [
            memory for memory in (getattr(ctx, "relevant_memories", None) or [])
            if isinstance(memory, dict) and memory.get("knowledge_id")
        ]
        lineage_ids = [
            str(memory["lineage_id"]) for memory in memories if memory.get("lineage_id")
        ]
        entry_ids = [
            str(memory["knowledge_id"]) for memory in memories
            if not memory.get("lineage_id") and memory.get("knowledge_id")
        ]
        resultMeta = getattr(result, "metadata", None) or {}
        if not memories:
            # 兼容直接注入 result.metadata 的装配/测试路径；真实检索仍优先用
            # 已过 scope 过滤的 ctx.relevant_memories。
            lineage_ids = [
                str(x) for x in (resultMeta.get("lineage_ids") or []) if x
            ]
            entry_ids = [
                str(x) for x in (resultMeta.get("knowledge_entry_ids") or []) if x
            ]
        metadata = getattr(ctx, "metadata", None)
        if not isinstance(metadata, dict):
            return
        # 溯源随**最终注入**的命中一起记：与血缘同一取数口径（被 scope 过滤掉的条目
        # 不算本轮引用），不另开一条从 result.metadata 反查的路。
        derivationById = {
            str(memory.get("lineage_id") or memory.get("knowledge_id") or ""):
                memory["derivation"]
            for memory in memories if isinstance(memory.get("derivation"), dict)
        }
        if derivationById:
            metadata["knowledge_derivation"] = derivationById
        if lineage_ids:
            metadata["knowledge_lineage_ids"] = list(dict.fromkeys(lineage_ids))
        if entry_ids:
            metadata["knowledge_entry_ids"] = list(dict.fromkeys(entry_ids))
            metadata["knowledge_entry_scores"] = {
                str(memory["knowledge_id"]): float(memory.get("score", 0.0) or 0.0)
                for memory in memories
                if not memory.get("lineage_id") and memory.get("knowledge_id")
            }

    @staticmethod
    def _recordExplicitToolOutcome(ctx: Any, toolMessages: Any) -> None:
        """只认工具记录里显式声明的 turn_outcome；不看 success，更不看文本。"""
        metadata = getattr(ctx, "metadata", None)
        if not isinstance(metadata, dict) or metadata.get("turn_outcome_override"):
            return
        try:
            from neurova.quality.outcomes import TURN_OUTCOMES
        except Exception:  # noqa: BLE001 - 质量模块缺席不阻断回复
            return
        for record in toolMessages or []:
            if not isinstance(record, dict):
                continue
            outcome = str(record.get("turn_outcome") or "").strip().lower()
            if outcome in TURN_OUTCOMES:
                metadata["turn_outcome_override"] = outcome
                return

    @staticmethod
    def _recordKnowledgeCitations(ctx: Any) -> None:
        """从回答的 citation 标记抽取被引用的知识事实 id（结构化，不做文本猜测）。"""
        registry = getattr(ctx, "citation_registry", None)
        reply = getattr(ctx, "reply", "")
        metadata = getattr(ctx, "metadata", None)
        if registry is None or not reply or not isinstance(metadata, dict):
            return
        try:
            from neurova.memory.citation import extract_citations

            knowledgeIds = {
                str(memory.get("knowledge_id"))
                for memory in (getattr(ctx, "relevant_memories", None) or [])
                if isinstance(memory, dict) and memory.get("knowledge_id")
            }
            citations = extract_citations(reply, registry)
            cited = [
                str(entry.get("fact_id"))
                for entry in citations
                if entry.get("fact_id")
            ]
            citedEntries = [
                str(entry.get("memory_id"))
                for entry in citations
                if entry.get("memory_id") in knowledgeIds
            ]
            if cited:
                metadata["knowledge_citation_ids"] = list(dict.fromkeys(cited))
            if citedEntries:
                metadata["knowledge_entry_citation_ids"] = list(
                    dict.fromkeys(citedEntries)
                )
        except Exception as exc:  # noqa: BLE001 - 引用抽取失败不阻断回复
            logger.debug("知识 citation 抽取跳过: %s", exc)

    def _recordKnowledgeCostInputs(self, ctx: Any) -> None:
        """记录检索侧成本输入：命中分数与上下文 token（模型 tokenizer 优先）。"""
        metadata = getattr(ctx, "metadata", None)
        if not isinstance(metadata, dict):
            return
        scores: Dict[str, float] = {}
        tokens: Dict[str, int] = {}
        entryTokens: Dict[str, int] = {}
        total_tokens = 0
        exact_all = True
        model = str(
            metadata.get("model")
            or metadata.get("provider_model")
            or self._current_model_name()
            or ""
        )
        try:
            from neurova.knowledge.token_count import countModelTokens
        except Exception:  # noqa: BLE001 - 分词器缺席不阻断检索
            return
        for memory in getattr(ctx, "relevant_memories", None) or []:
            if not isinstance(memory, dict):
                continue
            # 只算知识命中：普通记忆也在这张表里，把它们计进知识成本会把
            # 记忆上下文摊进未归因桶，读数就假了。
            if not memory.get("knowledge_id"):
                continue
            try:
                count, exact, _source = countModelTokens(
                    str(memory.get("content") or ""), model=model
                )
            except Exception:  # noqa: BLE001 - 单条分词失败不顶住整轮
                exact_all = False
                continue
            total_tokens += count
            exact_all = exact_all and exact
            lineage_id = memory.get("lineage_id")
            if not lineage_id:
                entryId = str(memory.get("knowledge_id") or "")
                if entryId:
                    entryTokens[entryId] = count
                continue
            key = str(lineage_id)
            try:
                scores[key] = float(memory.get("score", 0.0) or 0.0)
            except (TypeError, ValueError):
                scores[key] = 0.0
            tokens[key] = count
        if scores:
            metadata["knowledge_lineage_scores"] = scores
        if tokens:
            metadata["knowledge_retrieval_tokens"] = tokens
        if entryTokens:
            metadata["knowledge_entry_retrieval_tokens"] = entryTokens
        if total_tokens:
            metadata["knowledge_retrieval_tokens_total"] = total_tokens
            metadata["knowledge_retrieval_tokens_estimated"] = not exact_all
            metadata["knowledge_retrieval_tokens_model"] = model

    async def _retrieve_crystallized_patterns(self, ctx: ChatContext):
        """结晶经验检索（使用 CrystallizedExperienceManager 深度模块）"""
        if not self.crystallized_experience_manager:
            return

        # 使用 CrystallizedExperienceManager 检索（支持重试、降级、缓存）
        result = await self.crystallized_experience_manager.retrieve(
            query=ctx.user_input,
            limit=3,
            use_cache=True,
            fallback_to_memory=True,
        )

        # 转换结果格式
        if result.experiences:
            ctx.crystallized_patterns = [
                {
                    "id": exp.id,
                    "content": exp.content,
                    "method": exp.method,
                    "confidence": exp.confidence,
                    "score": exp.score,
                    "source": exp.source,
                }
                for exp in result.experiences
            ]

        # 记录检索统计
        logger.info(
            f"Crystallized experience retrieval completed: "
            f"status={result.status.value}, source={result.source}, "
            f"experiences={len(result.experiences)}, latency={result.latency_ms:.1f}ms"
        )

        # 记录到追踪系统
        if ctx.reasoning_trace_id and self.trace_manager:
            self.trace_manager.add_step(
                ctx.reasoning_trace_id,
                "crystallize",
                ctx.user_input,
                f"检索到 {len(ctx.crystallized_patterns)} 条结晶经验 (状态: {result.status.value})",
            )

    def _retrieve_ekb_experience(self, ctx: ChatContext):
        """EKB 相似经验检索（同步、有界、失败静默）。

        查 data/experience_knowledge.db 中与当前输入相似的历史经验（≤3 条），
        填充 ctx.experience_items——orchestrator 池路径据此归档 + 以
        `[经验]` 注入。查询失败不阻断主流程。

        工单 006：每条 EKB 条目带行 id，并把本轮注入的 id 集立进 turn_context，
        回合末据此回写采纳结果；任何一条路径走完都必须重立该集（含清空），
        否则会沿用上一轮的身份集把账记到错误的行上。
        """
        from neurova.core.turn_context import set_turn_injected_experiences

        if ctx.experience_items or not ctx.user_input:
            set_turn_injected_experiences([])
            return
        try:
            from neurova.skills.experience_knowledge_base import (
                get_experience_knowledge_base,
            )

            hits = get_experience_knowledge_base().find_similar_experiences(
                skill_name=None,
                context={"user_input": ctx.user_input},
                limit=3,
                agent_id=str(getattr(self.config, "agent_id", "") or "") or None,
            )
            items = []
            queue = getattr(self._agent, "question_queue_manager", None)
            user_id = (ctx.metadata or {}).get("user_id") or (ctx.metadata or {}).get("neuser_id")
            if queue is not None and user_id:
                lessons = queue.retrieve_lessons(
                    get_experience_knowledge_base(), ctx.user_input,
                    str(getattr(self.config, "agent_id", "") or ""), user_id,
                )
                for lesson in lessons:
                    items.append({
                        "content": (f"[用户指导，未经执行验证] 来源: growth_question:{lesson['question_id']} "
                                    f"revision:{lesson['revision']}\n问题: {lesson['question']}\n回答: {lesson['answer']}"),
                        "source": "growth_lesson", "status": "retrieved",
                        "question_id": lesson["question_id"], "revision": lesson["revision"],
                    })
            from neurova.skills.models import outcomeMark, outcomeState

            for hit in hits or []:
                if not isinstance(hit, dict) or hit.get("skill_name") == "growth_answer":
                    continue
                hit_ctx = hit.get("context") or {}
                user_side = (
                    str(hit_ctx.get("user_input", ""))
                    if isinstance(hit_ctx, dict)
                    else str(hit_ctx)
                )
                hit_result = hit.get("result")
                if isinstance(hit_result, dict):
                    reply_side = str(
                        hit_result.get("reply_excerpt")
                        or hit_result.get("output")
                        or ""
                    )
                elif hit_result:
                    reply_side = str(hit_result)
                else:
                    reply_side = ""
                # 工单 004 边界：三态原样带走。工单 016 补一处——`bool(...)`
                # 把未测量（NULL）折成 False 传给下游（池归档、去重优先级、
                # 最终进 prompt 的那一行都据此判断）。真相在库里，传动轴只负责
                # 原样搬运，不得在这里做二次解释。
                # 记号与归一都取 `skills.models` 的单源词汇（折叠点被逐条改完
                # 之后，剩下的失效模式是"每人各写一份三元表达式"）。
                mark = outcomeMark(hit.get("success"))
                items.append(
                    {
                        "content": f"{mark} {user_side[:80]} → {reply_side[:80]}",
                        "source": "ekb",
                        "success": outcomeState(hit.get("success")),
                        # 工单 006：回写身份。growth_lesson 条目住在另一张表，
                        # 刻意不带 id，避免把账记到错误的行上
                        "id": hit.get("id"),
                        # 工单 007：注入优先级按采纳证据算，证据必须随条目带到消费方
                        "adoption_outcome": hit.get("adoption_outcome"),
                        # 工单 015：人工处置态同理——没带到消费方，降权就永远读不出来
                        "operator_disposition": hit.get("operator_disposition"),
                        "similarity_score": hit.get("similarity_score"),
                    }
                )
            set_turn_injected_experiences(
                [i["id"] for i in items if i.get("source") == "ekb" and i.get("id") is not None]
            )
            if items:
                ctx.experience_items = items
                logger.debug("EKB 经验检索命中 %s 条", len(items))
        except Exception as e:  # noqa: BLE001 - 经验检索失败不阻断主流程
            set_turn_injected_experiences([])
            logger.debug("EKB 经验检索跳过: %s", e)
