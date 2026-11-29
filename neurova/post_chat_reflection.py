# -*- coding: utf-8 -*-
"""PostChat 反思、澄清提问与动机观察。"""

import time
from typing import Optional

from neurova.cognitive_layers.dreaming_feedback import proactiveSuppressed
from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionType
from neurova.cognitive_layers.turn_pacing import resolveMotivationQuestionInterval
from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


class PostChatReflectionMixin:
    async def _step_reflection(self, user_input: str, reply: str):
        """Step 8.5: 交互后反思 — 生成反思日志

        触发条件（可配置）：
        1. 用户表达了困惑或不满意（关键词匹配）
        2. Agent 回复了不确定的内容（关键词匹配）
        3. 每 N 轮对话强制反思（REFLECTION_TURN_INTERVAL）
        """
        step_name = "reflection"
        start_time = time.time()

        growth_log_manager = self._get_dependency("growth_log_manager")
        if not growth_log_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="growth_log_manager not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        should_reflect = self._should_reflect(user_input, reply)
        if not should_reflect:
            logger.debug("反思条件未满足，跳过 Step 8.5")
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="Reflection conditions not met",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            reflection_type = self._infer_reflection_type(user_input, reply)
            title = f"对话反思 - {reflection_type.value}"
            is_confusion = any(kw in user_input.lower() for kw in self.REFLECTION_CONFUSION_KEYWORDS)
            is_uncertain = any(kw in reply.lower() for kw in self.REFLECTION_UNCERTAINTY_KEYWORDS)
            # 根因修复（2026-09-15）：原 user_input[:200]/reply[:200] 在生成时
            # 就把正文切掉——反思日志落库即永久残缺（详情弹窗看到的半句即此）。
            # 全文只在存储层，截断收口到展示/注入侧（orchestrator 注入封顶 + 前端预览）。
            # P1 教训化：原 insights=[] 恒为空 → 注入进 prompt 的"反思"只是原始回声，
            # 无指导性。现确定性合成教训句，insights[0] 进注入（orchestrator/injector
            # 均优先取 insights[0]），全文对话仍完整保留在正文尾部（存储无损契约不变）。
            lesson, action = self._compose_reflection_lesson(user_input, reply, is_confusion, is_uncertain)
            content = f"{lesson}\n用户输入: {user_input}\nAgent 回复: {reply}"
            context = {
                "trigger": self._get_reflection_trigger_reason(user_input, reply),
                "source": "post_chat",
                "user_input_length": len(user_input),
                "reply_length": len(reply),
            }
            insights = [lesson]
            action_items = [action]
            confidence = 0.5

            # P0c 效力反馈：用户困惑 = 对本轮被注入的反思的负证据（注入了仍困惑）。
            # 只降不删：register_negative_feedback 跌破阈值转 rejected，脱离恒定注入
            # 但原文仍可语义召回。仅困惑降权——回复含不确定词是 Agent 自我怀疑，
            # 不构成对旧注入的否定。
            if is_confusion:
                from neurova.core.turn_context import get_turn_injected_reflections

                for rid in get_turn_injected_reflections() or []:
                    growth_log_manager.register_negative_feedback(rid)

            entry = await growth_log_manager.generate_log(
                type=reflection_type,
                title=title,
                content=content,
                context=context,
                insights=insights,
                action_items=action_items,
                confidence=confidence,
            )

            # 根因修复: QuestionQueueManager 此前零调用——反思检测到困惑/不确定时
            # 生成澄清型问题入队，形成 反思 → 问题队列 → 上下文注入/主动提问 的闭环
            question_manager = self._get_dependency("question_queue_manager")
            if question_manager and (is_confusion or is_uncertain):
                try:
                    from neurova.cognitive_layers.meta_cognition_layer.question_queue import QuestionPriority

                    if is_confusion:
                        q_content = f"用户对「{user_input[:60]}」有困惑，主动询问具体哪里不清楚"
                        q_priority = QuestionPriority.HIGH
                    else:
                        q_content = f"回答「{user_input[:60]}」时存在不确定，主动确认是否需要补充信息"
                        q_priority = QuestionPriority.NORMAL

                    pending_contents = {q.content for q in question_manager.get_pending_questions()}
                    if q_content not in pending_contents:
                        question_manager.generate_question(
                            content=q_content,
                            priority=q_priority,
                            metadata={"source": "reflection", "reflection_id": entry.id if entry else ""},
                        )
                        logger.info("❓ 澄清型问题已入队: %s", q_content[:50])
                except Exception as qe:
                    logger.debug("生成澄清型问题失败: %s", qe)

            if entry:
                logger.info(
                    f"🧠 反思日志已生成: {entry.id} (类型: {reflection_type.value}, 触发: {context['trigger']})"
                )
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"Reflection log generated: {entry.id}",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"reflection_id": entry.id, "type": reflection_type.value},
                    )
                )
            else:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.FAILED,
                        message="Failed to generate reflection log",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
        except Exception as e:
            logger.warning("Step 8.5 反思日志生成失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    def _compose_reflection_lesson(
        self, user_input: str, reply: str, is_confusion: bool, is_uncertain: bool
    ) -> "tuple[str, str]":
        """确定性合成教训句与行动项（P1 教训化，零 LLM）。

        触发路径与 _should_reflect 的三分支一一对应；关键词取首个命中，
        让"下次怎么办"进注入（insights[0]），而不是原始对话回声。
        """
        if is_confusion:
            kw = next((k for k in self.REFLECTION_CONFUSION_KEYWORDS if k in user_input.lower()), "")
            return (
                f"用户对回答表示困惑或不满（命中「{kw}」）：下次先复述确认用户真正关心的点，再给出针对性回答",
                "回答前确认用户关注点，答后主动询问是否解决了疑问",
            )
        if is_uncertain:
            kw = next((k for k in self.REFLECTION_UNCERTAINTY_KEYWORDS if k in reply.lower()), "")
            return (
                f"回答中存在不确定表述（命中「{kw}」）：下次先补充信息来源或先向用户澄清所需信息",
                "对不确定结论标注依据，必要时先提问再作答",
            )
        return (
            "周期性反思：回顾本轮对话的信息缺口与用户反馈信号",
            "关注后续轮次用户反馈以校准回答风格",
        )

    def _should_reflect(self, user_input: str, reply: str) -> bool:
        """判断是否应该触发反思"""
        user_lower = user_input.lower()
        reply_lower = reply.lower()

        # 用户表达困惑
        if any(kw in user_lower for kw in self.REFLECTION_CONFUSION_KEYWORDS):
            return True

        # Agent 回复不确定
        if any(kw in reply_lower for kw in self.REFLECTION_UNCERTAINTY_KEYWORDS):
            return True

        # 周期性反思
        turn_count = getattr(self._agt, "turn_count", 0)
        # Mock/异常类型防御：非 int 视为 0
        if not isinstance(turn_count, int):
            turn_count = 0
        if turn_count > 0 and turn_count % self.REFLECTION_TURN_INTERVAL == 0:
            return True

        return False

    def _infer_reflection_type(self, user_input: str, reply: str) -> "ReflectionType":
        """根据对话内容推断反思类型

        映射关系:
        - 错误/失败 → ERROR
        - 问题/怎么 → IMPROVEMENT
        - 决定/选择 → STRATEGY
        - 不确定性 → PERFORMANCE
        - 默认 → INSIGHT
        """
        from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionType as RT

        user_lower = user_input.lower()
        reply_lower = reply.lower()

        if any(kw in user_lower for kw in ["错误", "失败", "出错", "bug"]):
            return RT.ERROR
        if any(kw in user_lower for kw in ["问题", "怎么", "如何", "为什么"]):
            return RT.IMPROVEMENT
        if any(kw in user_lower for kw in ["决定", "选择", "应该"]):
            return RT.STRATEGY
        if any(kw in reply_lower for kw in self.REFLECTION_UNCERTAINTY_KEYWORDS):
            return RT.PERFORMANCE

        return RT.INSIGHT

    def _get_reflection_trigger_reason(self, user_input: str, reply: str) -> str:
        """获取反思触发原因"""
        user_lower = user_input.lower()
        reply_lower = reply.lower()

        for kw in self.REFLECTION_CONFUSION_KEYWORDS:
            if kw in user_lower:
                return f"用户困惑关键词: {kw}"

        for kw in self.REFLECTION_UNCERTAINTY_KEYWORDS:
            if kw in reply_lower:
                return f"Agent 不确定性关键词: {kw}"

        turn_count = getattr(self._agt, "turn_count", 0)
        # Mock/异常类型防御：非 int 视为 0
        if not isinstance(turn_count, int):
            turn_count = 0
        if turn_count > 0 and turn_count % self.REFLECTION_TURN_INTERVAL == 0:
            return f"周期性反思 (turn={turn_count})"

        return "未知触发"

    async def _step_proactive_question(self, user_input: str, reply: str) -> Optional[str]:
        """Step 10: 分析对话后决定是否主动提问

        根因修复: 原依赖 proactive_question_manager 全仓无实例化（恒 None，
        步骤恒 SKIPPED 死路）。统一接入 mem_core 构造的 QuestionQueueManager：
        弹出最高优先级待提问问题并标记已提问（进入冷却期）。

        E3 动机调制：出队前按 purpose/autonomy 强度查最小全局出队间隔
        （resolveMotivationQuestionInterval），距上次提问不足间隔则本轮不出队
        （SKIPPED，动机强度低 → 主动提问频率上限收紧）。强度经
        MotivationLedger.snapshot() 既有口径读取（与 /growth/motivation 端点
        同一事实源）；无账本不调制（保持原行为，不凭空造 0.5）。主动提问是
        "主动帮助/贡献"（purpose）与"自发行动"（autonomy）的表达，故取这两驱
        等权混合；competence/growth 描述任务与知识状态，不参与出队调制。

        Returns:
            主动提问内容（如果没有则返回 None）
        """
        step_name = "proactive_question"
        start_time = time.time()

        question_manager = self._get_dependency("question_queue_manager")
        if not question_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="question_queue_manager not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return None

        # Dreaming 判定面（项 7）：active 的 proactive_ask/suppress 规则在册时本轮不出队。
        if proactiveSuppressed():
            self._step_results.append(StepResult(
                step_name=step_name, status=StepStatus.SKIPPED,
                message="dreaming rule: proactive_ask suppressed",
                duration_ms=(time.time() - start_time) * 1000))
            return None

        try:
            # 动机调制闸门：低强度 → 拉长最小出队间隔（不改变提问内容与队列本身）
            now = time.time()
            intensity: Optional[float] = None
            ledger = self._get_dependency("intrinsic_motivation")
            if ledger:
                try:
                    drives = ledger.snapshot().get("drives", {})
                    intensity = (
                        float(drives.get("purpose", {}).get("intensity", 0.5))
                        + float(drives.get("autonomy", {}).get("intensity", 0.5))
                    ) / 2.0
                except Exception as e:  # noqa: BLE001 - 取数失败不阻断提问主链
                    logger.debug("动机强度读取失败，本轮跳过出队调制: %s", e)
                    intensity = None
            min_interval = (
                resolveMotivationQuestionInterval(intensity) if intensity is not None else 0.0
            )
            if now - getattr(self, "_lastProactiveAskAt", 0.0) < min_interval:
                message = (
                    f"motivation-gated: 强度 {intensity:.3f}，"
                    f"最小出队间隔 {min_interval:.0f}s 未到，本轮不出队"
                )
                logger.debug("动机调制: %s", message)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message=message,
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"motivation_intensity": round(intensity, 4), "min_interval_s": min_interval},
                    )
                )
                return None

            entry = question_manager.get_next_question()
            if entry:
                self._lastProactiveAskAt = now
                question_manager.mark_asked(entry.id)
                # 主动行为账本：提问是真实发生的主动行为（2026-09-15 真实化接线）
                engine = self._get_dependency("proactive_behavior_engine")
                if engine:
                    try:
                        engine.record_action(
                            action_type="communication",
                            trigger=f"proactive_question:{entry.id}",
                            content=entry.content,
                        )
                    except Exception as ae:
                        logger.debug("主动行为记录失败: %s", ae)
                logger.info("🤔 主动提问: %s", entry.content[:50])
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"Proactive question: {entry.content[:50]}",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={"question": entry.content, "question_id": entry.id},
                    )
                )
                return entry.content

            logger.debug("问题队列无待提问问题（或全部处于冷却期）")
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="No pending questions in queue",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
        except Exception as e:
            logger.warning("Step 10 主动提问决策失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

        return None

    async def _step_motivation_observations(
        self,
        user_input: str,
        reply: str,
        cognitive_score: float,
        proactive_question: Optional[str],
    ) -> None:
        """Step 10.5: 动机观察（2026-09-15 真实化）——把本轮真实信号灌入 MotivationLedger

        信号源（不造假）：
        - 能力感: 本轮步骤无 FAILED 即成功，难度按输入长度估算
        - 成长感: Step 8 认知分析分作为理解度，输入前 60 字作为概念
        - 自主性: 本轮主动提问发生即记录（satisfaction=0.7）
        - 使命感: 不在本步（信号源=用户对主动提问的回答，见 growth 端点回流）
        """
        step_name = "motivation_observations"
        start_time = time.time()

        ledger = self._get_dependency("intrinsic_motivation")
        if not ledger:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="intrinsic_motivation not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            failed_this_round = any(r.status == StepStatus.FAILED for r in self._step_results)
            difficulty = min(1.0, max(0.05, len(user_input) / 500.0))
            ledger.observe_competence(success=not failed_this_round, difficulty=difficulty)

            concept = user_input[:60].strip() or user_input[:60]
            if concept:
                ledger.observe_growth(concept=concept, understanding=round(float(cognitive_score or 0.5), 3))

            if proactive_question:
                ledger.observe_autonomy(choice=str(proactive_question)[:80], satisfaction=0.7)

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message="Motivation observations recorded",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={"success": not failed_this_round, "difficulty": round(difficulty, 3)},
                )
            )
        except Exception as e:
            logger.warning("动机观察失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
