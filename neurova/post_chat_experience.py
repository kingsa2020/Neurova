# -*- coding: utf-8 -*-
"""PostChat 经验、技能漏斗、工作流与对话规则沉淀。"""

import asyncio
import time

from neurova.core.logger import get_logger
from neurova.post_chat_contracts import StepResult, StepStatus

logger = get_logger(__name__)


class PostChatExperienceMixin:
    @staticmethod
    def _turn_structure_key(ticket) -> str:
        """本轮的工具序列结构指纹——与咽喉票据的 `structure_key` 同函数产出。

        单源在同名函数 `creation_governance.structure_key`（票据写入侧也用它），
        这里只是把已解析出的 steps 再喂一次，**不另写第二份指纹算法**。
        """
        if not ticket.steps:
            return ""
        try:
            from neurova.skills.creation_governance import structure_key

            return structure_key([dict(step) for step in ticket.steps]) or ""
        except Exception:  # noqa: BLE001 - 指纹算不出就不落该键（不阻断沉淀）
            logger.debug("结构指纹计算跳过", exc_info=True)
            return ""

    async def _step_record_experience(
        self,
        user_input: str,
        reply: str,
        save_memory: bool,
    ):
        """通过统一进化引擎记录经验"""
        step_name = "record_experience"
        start_time = time.time()

        # Bug #3 fix: save_memory=False 时跳过经验记录，避免写入 evolution
        # 原代码无条件执行，导致 save_memory=False 仍触发 evolution 记录
        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, skip experience recording",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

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

        try:
            tool_messages = self._agt._collect_tool_messages()
            tools_used = list(set(tm.get("tool_name", "unknown") for tm in tool_messages))

            # 记录经验到进化系统（只调用一次）
            if hasattr(evolution, "on_experience_recorded"):
                from neurova.evolution.evolution_facade import EvolutionFacade
                facade = EvolutionFacade(evolution)
                # P-5 → 工单 002 → 工单 010：成败来源改为服务端票据优先。
                # 002 让 `success` 位开始携带信息（只读 `tool_result`，无回执即
                # None），但它读的是本轮工具执行自己的回执；010 把它降为**旁路
                # 证据**：`creation_governance` 的票据口径更严（还要求结果非空、
                # 非策略拒绝、按独立任务算失败粘性），有结论即覆盖本轮回执。
                # 无票据 ⇒ 记录聚合继续决定成败位，但落库标 `unevidenced`（D1）。
                from neurova.evolution.objective_evidence import resolve_ticket_evidence

                ticket = resolve_ticket_evidence(self._agent, tool_messages)
                tool_success = ticket.outcome
                # agent 级隔离: 显式传本 agent 的结晶器。单例上的
                # evolution.crystallizer 会被多 agent 初始化 last-writer-wins
                # 覆盖,不传会把 A agent 的经验结晶进 B agent 的库
                # record_experience 是同步重活：内部 on_experience_recorded →
                # _maybe_trigger_rsi → run_iteration（含 ShadowVerify 子进程，
                # 实测 ~30s）。本步骤跑在事件循环线程，直接调用会冻住循环、
                # 把 SSE 的 done 拖后数十秒——与 A-13 对 rsi_iteration 的处置
                # 同款，移入工作线程。
                await asyncio.to_thread(
                    facade.record_experience,
                    text=f"用户: {user_input}\n助手: {reply}",
                    task=user_input,
                    tools=tools_used,
                    success=tool_success,
                    crystallizer=getattr(self._agent, "crystallizer", None),
                )
                logger.info("📚 对话经验已记录 (工具: %s, 票据: %s)", tools_used, ticket.lookup)

                # EKB 写入闭环：同步沉淀到经验知识库（注入侧
                # context/injector._build_experience_context 的数据源）。
                # 此前 EKB 只读不写，"相关经验"注入永远查不到对话沉淀。
                adoption_writeback = 0
                try:
                    from neurova.skills.experience_knowledge_base import (
                        ExperienceKnowledgeBase,
                        ExperienceRecord,
                    )

                    skill_tag = ",".join(tools_used[:3]) if tools_used else "chat"
                    # 单例复用（复审残余点 B）：每轮 new 连接不 close 是连接 churn，
                    # 模块单例长期存在零成本
                    from neurova.skills.experience_knowledge_base import (
                        get_experience_knowledge_base,
                    )

                    ekb = get_experience_knowledge_base()
                    # 工单 009：置信度取四态语义（未测量 ⇒ NULL，不得由 success
                    # 二值折算）；耗时取咽喉累加的轮级聚合。两者此前在生产写侧
                    # 都无人写入（库实测 nonNULL 0/103）。
                    # 工单 016：耗时同为三态——未测量 NULL，测到则原样落（含 0.0）。
                    from neurova.core.turn_context import (
                        get_turn_tool_elapsed_measurement,
                    )

                    ekb.add_experience_record(
                        skill_name=skill_tag,
                        exp=ExperienceRecord(
                            skill_name=skill_tag,
                            context={
                                "user_input": user_input,
                                # 结构身份（工具序列 + 参数形状的指纹，**只存
                                # 指纹不存参数明文**）：让"这串工具该怎么传参"
                                # 成为可查询的事实，同时不落敏感参数内容。
                                "structure_key": self._turn_structure_key(ticket),
                            },
                            result={"reply_excerpt": reply[:200]},
                            # 工单 004：`bool(None)` 把"本轮没有客观回执"折成失败，
                            # 于是库里三分变两分。三态原样落库（NULL=未测量）。
                            success=tool_success,
                            feedback=user_input[:100],
                        ),
                        # A-03 同根因命中点：Agent.agent_id 不存在（在 config 上），
                        # 原写法恒 None，EKB 沉淀记录永远归属不了 agent
                        agent_id=str(getattr(self._agent.config, "agent_id", "") or "") or None,
                        session_id=str(getattr(self._agent, "session_id", "") or "") or None,
                        # 工单 016：三态原样落库——`or None` 曾把"测到 0.0"
                        # （工具真跑了，耗时落在时钟粒度之下）折成 NULL"未测量"，
                        # 于是同一列上"没跑工具"与"跑了但很快"不可分辨。
                        execution_time=get_turn_tool_elapsed_measurement(),
                        # 置信度是"这条经验值多少"的读数：只有服务端票据带结论时
                        # 才有值，未测量保持 NULL（不写 0.5 之类占位）。
                        confidence_score=(
                            None if ticket.ticket is None else (1.0 if ticket.ticket else 0.0)
                        ),
                        # 工单 002→008→010：形成侧第三态走一等列 evidence_state。
                        # 等级只认服务端票据（`ticket.evidence`）——002 的记录聚合
                        # 在无票据时仍是成败位的来源，但它不再是"有证据"。
                        evidence=ticket.evidence,
                        # 工单 001：把可核原料交给共享逐字可核闸。`result` 是本轮
                        # 模型输出，它引用的路径/URL/版本号必须能在本轮证据（用户
                        # 输入 + 回复）里找到；找不到即记 `violated` 并在检索侧降权。
                        # 不阻塞写入：经验是概率性资产，阻塞会让检索面大面积失声，
                        # 而一条编造的经验只是"这次别照它做"。
                        evidence_text="%s\n%s" % (user_input or "", reply or ""),
                    )
                    # 工单 006：按本轮注入身份集回写采纳结果，成败取票据优先的
                    # 三态（None 记 unevidenced，不是"成功"也不是"失败"）。
                    # 未注入 ⇒ record_injection_adoption 直接返回 0，不写任何行。
                    from neurova.core.turn_context import get_turn_injected_experiences

                    adoption_writeback = ekb.record_injection_adoption(
                        get_turn_injected_experiences(), tool_success
                    )
                except Exception as ekb_error:  # noqa: BLE001 - 沉淀失败不阻断主流程
                    logger.debug("经验知识库写入失败（不阻断）: %s", ekb_error)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"Experience recorded with {len(tools_used)} tools",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={
                            "tools_used": tools_used,
                            # 回写行数进观测面：008 的质量指标要能区分"没注入"与
                            # "注入了但回写通路断了"
                            "adoption_writeback": adoption_writeback,
                            # 工单 010：取证过程本身必须可观测——"查不到票"与
                            # "查不了票"在库里都是 unevidenced，只有在观测面分得开
                            # 才不会被误读成"这个 agent 从来没有客观回执"
                            "ticket_state": ticket.lookup,
                            "ticket_reason": ticket.verdict.reason,
                        },
                    )
                )
            else:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="evolution has no on_experience_recorded method",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
        except Exception as e:
            logger.warning("经验记录失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_skill_funnel_flush(self, reply: str, actual_session_id: str = "",
                                       save_memory: bool = True) -> None:
        """Step 9.06: 技能质量漏斗 + 信任观测回写。

        读本轮 tool_executor 写入 turn_context 的技能派发账本，按
        compute_skill_funnel_update 归因（兜底完成不计功）写穿 manifest usage；
        再由 compute_trust_observations 派生每技能一个独立任务观测
        （task 身份 = session#turn，服务层按 task_id 去重）喂信任状态机。
        任务完成口径：post-chat 仅在回复成功生成后执行，reply 非空即视为
        本轮任务完成（空回复=未产出，不记 completion）。

        Wave H-W1 三层库：账本条目自带 (pool, owner_key) 归属，按库分组后
        经 library_service 路由回写各库实例——agent 副本记 agent 账、user
        副本记 user 账、public 副本记公共聚合账（缺 owner 的条目回退本
        agent 视图，与 Wave A/B 既有语义一致）。
        """
        from neurova.core.turn_context import get_turn_count, get_turn_skill_funnel
        from neurova.skills.skill_service import (
            compute_skill_funnel_update,
            compute_trust_observations,
        )

        entries = get_turn_skill_funnel()
        if not entries:
            return
        # 评测/只读轮（save_memory=False）不得写漏斗：信任状态机与用量账本一旦
        # 收下试评轮，就分不清"真用户点名了它"与"评测臂跑了它"——这条信号进来就
        # 洗不掉（票面 2026-10-09 D3 拍板：补 save_memory 尊重，不新造 eval_mode 旗标，
        # 后者会成为"评测态"的第二处定义）。
        if not save_memory:
            self._step_results.append(
                StepResult(
                    step_name="skill_funnel_flush",
                    status=StepStatus.SKIPPED,
                    message="save_memory=False, skip skill funnel and trust writeback",
                )
            )
            return
        task_completed = bool(reply and reply.strip())
        agent_id = str(getattr(self._agent.config, "agent_id", "") or "")
        if not agent_id:
            return

        # 按 (pool, owner) 分组（默认 agent+本 agent——无库参数条目零变化）
        groups: dict = {}
        for e in entries:
            pool = str(e.get("pool") or "agent")
            owner = str(e.get("owner_key") or "") or agent_id
            groups.setdefault((pool, owner), []).append(e)

        from neurova.skills import library_service as lib

        task_id = f"{actual_session_id or 'anon'}#{get_turn_count()}"
        for (pool, owner), group in groups.items():
            updates = compute_skill_funnel_update(group, task_completed=task_completed)
            observations = compute_trust_observations(group, task_completed)
            if not updates and not observations:
                continue
            try:
                service = lib.get_library(pool, owner if pool != lib.POOL_USER else owner)
            except ValueError as route_err:
                logger.warning("技能账本路由失败（pool=%s owner=%s）: %s", pool, owner, route_err)
                continue
            for skill_id, delta in updates.items():
                service.record_skill_funnel(skill_id, **delta)
            for skill_id, outcome in observations.items():
                service.record_trust_observation(skill_id, outcome, task_id=task_id)

    async def _step_record_workflow_experience(
        self,
        user_input: str,
        reply: str,
        session_id: str,
    ):
        """Step 9.05: 记录工作流执行经验到记忆系统

        从 Neurflow 执行引擎获取最近的执行记录，将成功的工作流执行经验
        存储到记忆系统中，以便后续对话中检索和复用。
        """
        step_name = "record_workflow_experience"
        start_time = time.time()

        # 获取工作流执行器
        neurflow_executor = self._get_dependency("neurflow_executor")
        if not neurflow_executor:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="neurflow_executor not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        memory_manager = self._get_dependency("memory_manager")
        if not memory_manager:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="memory_manager not available",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            # 获取最近的执行记录（5分钟内）
            recent_executions = neurflow_executor.get_recent_executions(
                agent_id=getattr(self._agt.config, "agent_id", None), limit=5
            )

            if not recent_executions:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="No recent workflow executions found",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )
                return

            # 记录每个成功执行的工作流经验
            recorded_count = 0
            for execution in recent_executions:
                # 只记录成功的执行
                if execution.status.value != "completed":
                    continue

                # 构建经验内容
                workflow_id = execution.workflow_id
                duration = execution.duration or 0
                outputs_summary = str(execution.outputs)[:200] if execution.outputs else "无输出"

                # 提取节点执行信息
                node_count = len(execution.node_results)
                successful_nodes = sum(
                    1 for node_result in execution.node_results.values() if node_result.status == "success"
                )

                experience_content = (
                    f"工作流 {workflow_id} 执行成功完成。"
                    f"包含 {node_count} 个节点，成功执行 {successful_nodes} 个。"
                    f"执行耗时 {duration:.2f} 秒。"
                    f"输出: {outputs_summary}"
                )

                # 存储到记忆系统
                metadata = {
                    "workflow_id": workflow_id,
                    "execution_id": execution.id,
                    "duration": duration,
                    "node_count": node_count,
                    "successful_nodes": successful_nodes,
                    "session_id": session_id,
                    "source": "neurflow_execution",
                    "execution_started_at": execution.started_at,
                    "execution_finished_at": execution.finished_at,
                }

                memory_id = memory_manager.remember(
                    content=experience_content,
                    memory_type="workflow_experience",
                    metadata=metadata,
                )

                if memory_id:
                    recorded_count += 1
                    logger.debug("工作流经验已记录: %s -> %s", workflow_id, memory_id)

            if recorded_count > 0:
                logger.info("🔄 已记录 %s 个工作流执行经验", recorded_count)
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.EXECUTED,
                        message=f"Recorded {recorded_count} workflow execution experiences",
                        duration_ms=(time.time() - start_time) * 1000,
                        data={
                            "recorded_count": recorded_count,
                            "total_executions": len(recent_executions),
                            "workflow_ids": [e.workflow_id for e in recent_executions],
                        },
                    )
                )
            else:
                self._step_results.append(
                    StepResult(
                        step_name=step_name,
                        status=StepStatus.SKIPPED,
                        message="No successful workflow executions to record",
                        duration_ms=(time.time() - start_time) * 1000,
                    )
                )

        except Exception as e:
            logger.warning("Step 9.05 工作流经验记录失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )

    async def _step_extract_conversation_rules(
        self,
        user_input: str,
        reply: str,
        session_id: str,
    ):
        """Step 9.96: 从对话提取规则并关联经验记忆

        1. 使用 LLM 提取对话中的因果/条件关系
        2. 注入 DependencyGraph
        3. 关联经验记忆
        4. 更新模式挖掘器
        """
        step_name = "extract_conversation_rules"
        start_time = time.time()

        # LLM 成本门控（治理遗留收口 2026-09-05）：本步骤每轮消耗一次 LLM 调用。
        # 管理面：治理设置 conversation_rules_enabled（设置页高级选项卡），
        # 优先级：env 显式设 0 强制关 > 治理设置值 > 默认关。
        import os as _os

        env_val = _os.environ.get("NEUROVA_CONVERSATION_RULES")
        if env_val == "0":
            # 运维后门：env 显式设 0 强制关（优先级最高）
            rules_enabled = False
        elif env_val == "1":
            rules_enabled = True
        else:
            try:
                from neurova.security.governance_settings import (
                    load_governance_settings,
                )

                rules_enabled = bool(
                    load_governance_settings().get("conversation_rules_enabled")
                )
            except Exception as e:  # noqa: BLE001 - 设置不可用维持默认关
                logger.debug("治理设置读取失败，规则提取维持默认关: %s", e)
                rules_enabled = False

        if not rules_enabled:
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.SKIPPED,
                    message="conversation rules disabled (LLM cost gate, default off)",
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
            return

        try:
            # 获取依赖组件
            dependency_graph = self._get_dependency("dependency_graph")
            rule_extractor = self._get_dependency("rule_extractor")

            if not rule_extractor:
                # 创建规则提取器
                from neurova.cognitive_layers.memory_layer.conversation_rule_extractor import (
                    ConversationRuleExtractor,
                )
                llm_client = self._get_dependency("llm_client")
                if not llm_client:
                    self._step_results.append(
                        StepResult(
                            step_name=step_name,
                            status=StepStatus.SKIPPED,
                            message="llm_client not available",
                            duration_ms=(time.time() - start_time) * 1000,
                        )
                    )
                    return

                # Bug #8 fix: dependency_graph=None 时不能传给 ConversationRuleExtractor 构造器
                # 原代码无条件传 dependency_graph（可能为 None），导致下游 AttributeError/TypeError
                if dependency_graph is None:
                    self._step_results.append(
                        StepResult(
                            step_name=step_name,
                            status=StepStatus.SKIPPED,
                            message="dependency_graph not available, cannot create rule_extractor",
                            duration_ms=(time.time() - start_time) * 1000,
                        )
                    )
                    return

                from neurova.cognitive_layers.memory_layer.entity_normalization import graphScope
                memory_manager = self._get_dependency("memory_manager")
                if memory_manager is None:
                    rule_scope = None
                else:
                    neuser_id, user_id = memory_manager.memoryScope()
                    rule_scope = graphScope(
                        getattr(memory_manager, "_agent_id", "default"),
                        neuser_id, user_id, {"session_id": session_id},
                    )
                rule_extractor = ConversationRuleExtractor(llm_client, dependency_graph, scope=rule_scope)

            # 1. 提取对话规则
            rules = await rule_extractor.extract(user_input, reply, session_id)
            logger.info("从对话提取到 %d 个规则", len(rules))

            # 2. 关联经验记忆（这个对话用到了什么工具？）
            tools_used = self._agt._collect_tool_messages()
            tool_names = list(set(tm.get("tool_name", "unknown") for tm in tools_used))

            # （经验融合器的写入已于 2026-11-12 退役：只写不读的断点——融合产物
            # 全仓零消费方，成败位的客观链由 EKB 沉淀承担。对照与案底见
            # tests/unit/cognitive/test_experienceMemoryFusionRetired.py。）

            # 4. 更新模式挖掘器
            # 工单 013：同上，只记服务端票据的三态（本步骤的 `turn_outcome` 是给
            # 融合器的旁路证据，不得在这里升格成模式的客观成功票）。
            pattern_miner = self._get_dependency("pattern_miner")
            if pattern_miner and len(tool_names) > 1:
                from neurova.evolution.objective_evidence import resolve_ticket_evidence

                pattern_miner.add_sequence(
                    tool_names,
                    success=resolve_ticket_evidence(self._agent, tools_used).ticket)

            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.EXECUTED,
                    message=f"Extracted {len(rules)} rules, {len(tool_names)} tools",
                    duration_ms=(time.time() - start_time) * 1000,
                    data={
                        "rules_count": len(rules),
                        "tools_used": tool_names,
                    },
                )
            )

        except Exception as e:
            logger.warning("Step 9.96 对话规则提取失败: %s", e)
            self._step_results.append(
                StepResult(
                    step_name=step_name,
                    status=StepStatus.FAILED,
                    message=str(e),
                    duration_ms=(time.time() - start_time) * 1000,
                )
            )
