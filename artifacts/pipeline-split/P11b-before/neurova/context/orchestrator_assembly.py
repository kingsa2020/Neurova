# -*- coding: utf-8 -*-
"""ContextOrchestrator 主上下文装配。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.context.models import TokenBudget
from neurova.context.orchestrator_reflection import (
    dedupe_experience_sources,
    select_reflection_logs,
)
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ContextAssemblyMixin:
    async def build_context(
        self,
        user_input: str,
        tool_memory_result: Optional[Dict] = None,
        auto_execute_result: Optional[Dict] = None,
        tool_decision: str = "do_not_execute",
        experience_items: Optional[list] = None,
        relevant_memories: Optional[list] = None,
        session_context: Optional[list] = None,
        crystallized_patterns: Optional[list] = None,
        voice_context: Optional[Dict] = None,
        citation_registry: Optional[Any] = None,
        chat_collab: bool = False,
        chat_room_id: str = "",
        chat_channel_group: bool = False,
        chat_channel: str = "",
        chat_group_id: str = "",
        retrieval_guidance: Optional[str] = None,
        # P1-6c：/replay 重放悬空轮时钉住的账本字节级视图（信封+输入）。
        # 提供时直接作为末条 user 消息，不重新推导信封（模型看到的与崩溃前一致）。
        pinned_view: Optional[str] = None,
    ) -> List[Dict]:
        """构建完整的 LLM 上下文（Phase 2-5）

        Args:
            user_input: 用户输入
            tool_memory_result: ToolMemory 检索结果（Phase 0）
            auto_execute_result: 肌肉记忆自动执行结果（含 status/result/error）
            tool_decision: 工具决策状态（auto_executed/timeout/failed/suggest/do_not_execute）
            experience_items: 经验检索结果（Phase 0.5）
            relevant_memories: 记忆检索结果（Phase 1）
            session_context: Session 文件提取的最近对话上下文（B3修复）
            crystallized_patterns: 结晶经验检索结果（认知图谱 PatternCrystallizer）
            voice_context: 语音上下文（ASR 元数据、情感分析等）
            citation_registry: P0#5 本轮引用句柄表（CitationRegistry）——注入
                记忆/知识时把长 UUID 压缩为 m1/k1 句柄；None 保持旧全 id 格式
            retrieval_guidance: 本轮检索侧受控指引（W4 歧义澄清）——挂在注入
                块首、随信封同受预算管辖；空则不注（D4 甲案：动态检索文本不进 system 行）

        Returns:
            上下文消息列表，可直接传给 LLM
        """

        from neurova.context_pool import ContextInput, ContextSource

        # SC-6：折叠后召回率读数的回合轴——每轮 build_context 推进一次；
        # 折叠事件（_noteFoldRecallEvent）与抽屉命中（semantic_drawer 埋点）
        # 都以本回合序记账，聚合面据此判"N 轮内"。fail-open：账本故障不阻断建图。
        try:
            from neurova.context.budget_report import noteContextTurn

            noteContextTurn(self._resolve_window_cache_key())
        except Exception:  # noqa: BLE001 - 读数账本故障不阻断建图
            pass

        # 构建工具描述
        tools_desc = await self.get_tools_description()

        # Phase 2: 构建系统提示——P1-4 处理器管线化（十轴专项·轴1）
        # 段序/跳过条件/文本与原手工 append 序列字节一致（默认注册表见
        # processor_pipeline.defaultSystemPipeline：identity→time→rules→
        # workspace_docs→skill_catalog→self_model；identity 冻结快照优先、
        # 无快照活值兜底）。插件经 pipeline.register(SystemSectionSpec(...))
        # 注入新段，不再改本方法。
        # P0-1/P0-3 防漂移钉：主链经默认处理器的 workspace_docs/skill_catalog
        # 段仍接 _workspace_docs_section() 与 _skill_catalog_section() 单源
        # helper（与 build_system_prompt 同源），双路径各自拼装的漂移不得重演。
        from neurova.context.processor_pipeline import defaultSystemPipeline

        _system_assembly = defaultSystemPipeline().assemble(self)
        system_instructions = _system_assembly.instructions
        for _failure in _system_assembly.failures:
            # 失败隔离留痕：单处理器失败不阻断装配，但必须诚实暴露。
            logger.warning("系统段处理器失败(不阻断装配): %s", _failure)

        # 使用配置的行为规则
        behavior_rules = list(self.config.behavior_rules or [])
        developer_instructions = list(behavior_rules)
        if tools_desc:
            developer_instructions.append(tools_desc)

        # N6：只读常驻面预算报告挪到窗口装配后记（见下方 recordContextBudget）——
        # 分桶读数要的是**当轮真实窗口载荷**，此处尚不可得。

        # Phase 2.5: 分析用户输入的情感状态（并更新长期情感状态机）
        agent_emotion = self._analyze_user_emotion(user_input)

        # Phase 2.8: 收集反思日志（P0a/P3 效力闭环：分层选择 ≤3 条 + 注入即
        # applied + 轮次痕迹。消费方式：经 context pool 无损归档，由语义召回
        # 按相关性取回——不再作为截断 system 行恒定直注）
        reflection_logs: list = []
        try:
            selected = select_reflection_logs(self.growth_log_manager)
            if selected:
                reflection_logs = [
                    {
                        "id": l.id,
                        "lesson": (l.insights[0] if l.insights else l.content) or l.title,
                        "title": l.title,
                        "reflection_type": l.type.value,
                        "status": l.status.value,
                    }
                    for l in selected
                ]
                # D5（B6-11）：**不再在选中那一刻记账**。能否到模型面前要过池的
                # 相关性门槛与信封压缩两层，账目记在这里就是幻影注入（实测：无关
                # 输入下 status=applied、痕迹里有 id，而视图里一行 [反思] 都没有）。
                # 候选项在此登记，记账统一落在装配出口 `_finishContext`。
                self._turnReflectionCandidates = list(selected)
        except Exception as e:
            logger.debug("反思日志获取跳过: %s", e)

        # Phase 3: 构建 ContextInput → ContextCollector → 候选池
        # session_context 包含完整的 user+assistant 历史（优先使用）
        # conversation_history 只有 user 消息且不更新（仅作 fallback）
        # P1-7：repair 配对完整性
        # 审计⑦：repair 必须在视图重建（剥 tool_calls）之后——先 repair 会在
        # tool_calls 在场时判"配对完整"保留 role:"tool"，随后重建剥掉
        # tool_calls → 孤儿 tool 消息直发 LLM（provider 400）。
        # 顺序：先重建 → repair 兜剥字段的残留 → 发模型。
        if session_context is not None:
            conversation_context = list(session_context)
        else:
            conversation_context = list(
                {"role": m["role"], "content": m["content"]} for m in (self.conversation_history or [])
            )

        # D5（B6-11）：本轮"对话原文"（当轮输入 + 会话历史）在此登记一次，供装配
        # 出口的进视图判定刨除（信封被整封弃掉时末条消息就是裸用户输入，历史窗口
        # 更是用户往轮原话——不刨就会把"用户提过"记成"教训进过视图"）。来源取
        # 本处**已算出的**那两份，不另推一份口径。
        from neurova.context.reflection_view import authoredTexts

        self._turnAuthoredTexts = authoredTexts(user_input, conversation_context)

        logger.info(
            "[CTX_TRACE] conversation_context=%d msgs, session_context_provided=%s",
            len(conversation_context),
            bool(session_context),
        )

        # 构建工具记忆上下文（包含执行状态）
        tool_memory_context = dict(tool_memory_result) if tool_memory_result else {}
        if auto_execute_result:
            tool_memory_context["auto_execute_result"] = auto_execute_result
        tool_memory_context["tool_decision"] = tool_decision

        if self.use_pool and self.context_pool:
            # ════════════════════════════════════════════════════════
            # 归档层（无损活水）：把可复用的上下文沉淀进池
            # 池 = 永久归档（不 clear、不驱逐、不裁剪），视图按需调取。
            # 目标：① 省 token（无关归档不进视图）② 永不丢失 ③ 缓存命中
            # ════════════════════════════════════════════════════════

            # P0-2：本轮作用域——归档那一刻就要随内容落进 metadata。
            # 读侧 `filter_by_scope` 的唯一判据是 `metadata["chat_scope"]`（缺失则
            # 退到 session_id 前缀，再缺则恒判 direct）→ 写入侧不打标，闸口形同虚设。
            # 与记忆侧共用 `scope_tag_for_turn`（单源），群轮 = room:<房间 id>。
            from neurova.collaboration.memory_scope import scope_tag_for_turn

            self._turn_collab = bool(chat_collab)
            self._turn_channel_group = bool(chat_channel_group)
            self._turn_channel = chat_channel or ""
            self._turn_channel_chat_id = chat_group_id or ""
            # 作用域只认**房间**：单聊轮必须是 direct，把会话 id 当房间会当场破坏隔离。
            self._turn_room_id = chat_room_id or (self._session_id or "")
            turn_scope = scope_tag_for_turn(
                collab=self._turn_collab, room_id=self._turn_room_id,
                channel_group=getattr(self, "_turn_channel_group", False),
                channel=getattr(self, "_turn_channel", ""),
                chat_id=getattr(self, "_turn_channel_chat_id", ""),
            )
            # T-03b 第二命中点：改前这里是 `chat_room_id or self._session_id or None`
            # ——非协作轮把 None 写进池归属，连带条目 metadata["session_id"] 缺失、
            # query() 的本会话优先排序退化、写穿台账的 session 列为 NULL。
            # 归属与缓存键必须取**同一条**回落链（`_resolveTurnSessionId`），
            # 各写一份就是第二份身份口径（教义第 6 条）。
            turn_session = self._resolveTurnSessionId()
            self._recordTurnIdentity(turn_session)

            # 池的唯一写入咽喉据此给**全部**写入方打作用域（含 swarm/voice/
            # 摘要回写等旁路）——写入侧单点接线，读侧闸口才有据可判。
            self.context_pool.turn_scope = turn_scope
            self.context_pool.session_id = turn_session

            # P2-5：降级不粘死——上一轮装配失败的部件在本轮重试一次。摘要器是
            # 唯一会被"装配失败"永久关掉的 LLM 能力（`_build_window_summarizer`
            # 闭包读 `pool._summarizer`，为 None 时窗口摘要链路整条停摆），故在
            # 真·每轮构建路径上重试；成功即恢复，读数同步转 enabled。
            self._retryContextAssemblies()

            # B4/003：本轮全部归档收进**一次事务**（判据 A2，规格 D8）。
            # 事务边界就是"本轮归档调用"——批内条目在批结束时一次提交，不做
            # 异步/后台缓冲刷盘（那会把崩溃窗口内的内容连同"已归档"的承诺一起丢）。
            with self.context_pool.archiveBatch():
                # 归档对话轮次（老轮次可被后续语义召回 → 对话永不丢失）
                # P1-1①：写入侧打标 + tool 结果以 TOOL_CALL 源归档（带 pairs_with）
                self._archive_conversation_to_pool(conversation_context)

                # 归档记忆（作用域由池的写入咽喉统一打标，见 pool.turn_scope）
                for memory in relevant_memories or []:
                    if isinstance(memory, dict):
                        content = memory.get("content", str(memory))
                    else:
                        content = str(memory)
                    self.context_pool.add_context(ContextInput(source=ContextSource.MEMORY, content=content))

                # 归档经验（D1 收敛：与结晶产物按内容键去重，结晶优先）
                for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
                    self.context_pool.add_context(
                        ContextInput(source=ContextSource.EXPERIENCE, content=f"{tag}{content}", priority=prio)
                    )

                # 归档反思日志（持久教训，可被语义召回）。2026-09-15 P3：归档
                # 全文教训+标题（无损池契约，受 draw 预算按相关性取回）；正文不再
                # 截断、也不再作为 system 行恒定直注（旧直注在下方"本轮产物"块删除）。
                for log in reflection_logs:
                    full = f"{log.get('lesson', str(log))}（{log.get('title', '')}）"
                    self.context_pool.add_context(
                        ContextInput(source=ContextSource.REFLECTION, content=full)
                    )

            # ════════════════════════════════════════════════════════
            # 视图层（按需调取 + 稳定前缀）
            # 顺序设计（缓存友好）：
            # [固定 system 前缀] → [对话窗口 append-only] →
            # [语义调取块] → [本轮瞬态] → [当前输入]
            # 调取块变化只影响尾部，不破坏前缀缓存。
            # ════════════════════════════════════════════════════════

            # 1. 固定 system 前缀（每轮字节级一致 → 前缀缓存命中）
            context: List[Dict] = []
            for instruction in system_instructions:
                context.append({"role": "system", "content": instruction})
            for instruction in developer_instructions:
                context.append({"role": "system", "content": instruction})

            # 2. 对话窗口（原始时序，append-only）
            # 修2（2026-09-09）：token 预算压缩——折叠发生在归档之后，
            # 被折叠消息原文已入池、可经 [历史回忆] 语义召回（零丢失）。
            # 审计⑦：视图重建剥 tool_calls/tool_call_id（只保留 role+content），
            # 先重建后 repair——残留 role:"tool" 此处转 user 注记，协议合法
            window_budget = self._effectiveWindowBudget(
                self._compute_window_budget(
                    system_instructions, developer_instructions, tools_desc
                )
            )
            # D4 甲案：窗口与信封共享同一个视图额度，因此**窗口侧先为信封留出保留额度**
            # ——否则窗口会把额度吃满，信封只能拿到负数被压成空串，检索产物静默消失。
            # 保留额度 = 信封额度下限（外壳 + 必然要放的部分）；召回内容按剩余额度取。
            envelope_reserve = self._ENVELOPE_MIN_TOKENS
            window_msgs = await self._apply_window_budget(
                conversation_context,
                max(0, window_budget - envelope_reserve),
                cache_key=self._resolve_window_cache_key(),
            )
            # microcompact（Anthropic context editing 对齐，2026-09-10）：
            # 保留最近 3 个工具结果原文，更早的替换为占位指针（池归档无损、
            # 可凭 [历史回忆] 召回）。工具输出通常占窗口大头，先清它比折叠
            # 对话文本收益最大且不破坏轮次结构。
            try:
                window_msgs = self._clear_old_tool_results(
                    window_msgs,
                    model_window_tokens=self._resolve_auto_compact_hard_limit(),
                )
            except Exception as e:  # noqa: BLE001 - 清除失败不阻断
                logger.debug("工具结果占位清除跳过: %s", e)
            # T-10d（工单 §11.5）：**在 repair 之前**观测重建产出的配对合法性。
            # 放 repair 之后计数恒为 0（它把孤儿 tool 行就地转成 user 注记），
            # 那是一条第 2 条禁止的"恒真判据"—— repair 是通用兜底，它会静默
            # 修好缺陷，而"重建有缺陷"这件事必须仍然可见。
            self._recordToolTurnReadout(window_msgs)
            try:
                from neurova.context.recovery import repair_tool_turns

                window_msgs = repair_tool_turns(window_msgs)
            except Exception as e:  # noqa: BLE001 - 修复故障不阻断上下文构建
                logger.debug("tool-turn 修复跳过: %s", e)
            # 行数按**实际发给模型**的形状刷新：与上段的配对读数各记一处，
            # 「重建产出合法」与「最终视图合法」因此可分，不是同一份账抄两遍。
            self._refreshToolRows(window_msgs)

            # N6：只读常驻面预算报告（不改写 prompt；路径见 /v1/context/budget）。
            # 在窗口装配后记：payload_buckets 分桶吃**当轮真实窗口载荷**
            # （window_msgs），并带当前模型的溢出保证金（B 卡合流口径）。
            try:
                from neurova.context.budget_report import recordContextBudget

                from neurova.context_pool import identityStrings as _identityStrings

                agent_id = _identityStrings(self._agent)[0] or "default"
                recordContextBudget(
                    str(agent_id or "default"),
                    {
                        # P1-4：命名段单源取自管线装配台账（含空段原值，与旧
                        # `xxx or ""` 口径一致）；behavior_rules/tools 两键
                        # 不在管线范围，维持原样。
                        **_system_assembly.sections,
                        "behavior_rules": "\n".join(str(x) for x in behavior_rules),
                        "tools": tools_desc or "",
                    },
                    messages=window_msgs,
                    model_id=str(getattr(self.config, "llm_model", "") or ""),
                )
            except Exception as budget_err:  # noqa: BLE001 - 观测面故障不阻断上下文
                logger.debug("常驻上下文预算记录失败: %s", budget_err)
            # 视图装配保留协议契约字段（含工具寻址字段）：`tool_call_id` / `name`
            # / `tool_calls` 被裁掉时，`_tool_placeholder` 的硬地址指针恒为空、
            # `repair_tool_turns` 也把完整的 tool 轮误判成孤儿转成 user 注记——
            # "凭 tool_call_id 直取归档原文"这条承诺在 pool 分支不可能成立（P2-4）。
            for msg in window_msgs:
                context.append({key: value for key, value in msg.items() if value is not None})

            # 3. 本轮检索产物（不经抽屉门槛——它们由上游检索链按当前
            # 查询专门检索，是"本轮相关"的定义本身；同时已归档供未来召回）
            #
            # D4 甲案（审计 P2-8）：这类**动态检索文本**不再以 `system` 行直注。
            # 理由两条（审计 §10.1 的裁决依据）：①`system` 行不在窗口预算管辖内
            # （窗口预算只覆盖对话消息），是唯一无上限的注入面；②`system` 角色
            # 权重最高且落在免疫句覆盖范围之外，而知识底座已接入外部来源。
            # 现在一律收进末条 user 消息的 <system-reminder> 信封，并与对话窗口
            # 同口径受 `compress_envelope` 确定性淘汰。
            blocks: Dict[str, list] = {
                "memories": [],
                "lessons": [],
                "experience": [],
                "emotion": [],
                "tooling": [],
                "history": [],
            }
            # E5：池分支补元认知教训注入——此前 lessons 只走非池分支
            # （builder → injector），生产主链路（use_pool=True）吃不到反思教训。
            # 经 `_unifiedInjector.buildMetacogLessons()` 复用同一选取逻辑
            # （≤3 条、过期不注，不造第二套）；注入形态与池内其他系统提醒一致
            # （<lessons> 信封块，受信封预算与压缩淘汰管辖）。
            _poolInjector = getattr(self, "_unifiedInjector", None)
            if _poolInjector is not None:
                _lessonsText = _poolInjector.buildMetacogLessons()
                if _lessonsText:
                    blocks["lessons"].append(_lessonsText)
            window_hashes = {
                ContextInput.compute_hash(ContextSource.CONVERSATION, msg["content"])
                for msg in window_msgs
            }
            injected_hashes = set(window_hashes)
            # 本轮刚折叠的消息当轮不召回（freshness 高分会立即命中，折叠白做）；
            # 下轮起窗口已滑走，恢复正常语义召回（连续性闭环）
            injected_hashes |= getattr(self, "_last_folded_hashes", set()) or set()
            for memory in relevant_memories or []:
                content = memory.get("content", str(memory)) if isinstance(memory, dict) else str(memory)
                injected_hashes.add(ContextInput.compute_hash(ContextSource.MEMORY, content))
                # P2-2 收口：携带溯源标记（模型可引用/归因；无标识字段格式不变）
                # P0#5：citation_registry 在场走句柄格式（m1/k1）
                try:
                    from neurova.memory.citation import render_memory_line

                    blocks["memories"].append(render_memory_line(memory, registry=citation_registry))
                except Exception:  # noqa: BLE001 - citation 失败退回旧格式
                    blocks["memories"].append(f"[记忆] {content}")
            for experience in experience_items or []:
                content = experience.get("content", str(experience)) if isinstance(experience, dict) else str(experience)
                injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, content))
                blocks["experience"].append(f"[经验] {content}")
            for pattern in crystallized_patterns or []:
                content = pattern.get("content", str(pattern)) if isinstance(pattern, dict) else str(pattern)
                crystallized_content = f"[结晶经验] {content}"
                injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, crystallized_content))
                blocks["experience"].append(f"[经验] {crystallized_content}")
            for question in self._collect_pending_questions():
                blocks["tooling"].append(f"[待探索问题] {question['content']}")

            # 4. 跨轮语义调取块：从归档池按当前输入召回**历史**相关内容
            # 排除已注入条目（窗口 + 本轮产物），只召回往轮归档
            # 审验闭环（2026-09-10）：draw 侧预算与窗口剩余空间联动——
            # 否则窗口折叠省下的 token 会被 draw 召回加倍吃回（实测
            # prompt 65920：draw 29 条归档撑爆）。固定前缀不占 draw 预算
            # （drawer 是池归档的独立额度）。
            # 单源额度：抽屉与信封共用**同一个**剩余额度。二者各留一份额度时，
            # 抽屉会按自己的份额取回内容、信封再按自己的份额把它们丢掉——
            # 表现形态就是"召回了但视图里没有"，即检索产物静默消失（教义第 2 条）。
            # 单源：与信封额度同一个 `_retrievalBudget`（改前此处与信封处各写一份公式）。
            # B6-9：本轮额度经**入参**透传（改前是 `drawer.max_tokens = ...` 就地改写
            # 构造期字段——同一字段在不同时刻含义不同，且下一轮忘了写就沿用上一轮的值）。
            try:
                retrievalBudget = self._retrievalBudget(
                    window_budget, window_msgs, blocks, user_input
                )
            except Exception as e:  # noqa: BLE001 - 预算联动失败不阻断召回
                logger.debug("draw 预算联动跳过: %s", e)
                retrievalBudget = None
            # 输入通道：纯输入锚（B10 泄漏解法——近轮话题条目在此通道过不了
            # 0.65 门槛，泄漏物理切断）。抽屉对 need 只编码一次。
            # 预算拆分（B10 双通道）：近轮通道占召回额度的 30%，输入通道用
            # 其余——两通道合计不超过召回额度，信封才装得下（compress_envelope
            # 不丢历史；实测超额时整个 history 块被丢）。
            recentBudget = (
                int(retrievalBudget * self._RECENT_CHANNEL_BUDGET_SHARE)
                if (self._dualChannelEnabled() and retrievalBudget)
                else 0
            )
            inputBudget = max(0, retrievalBudget - recentBudget) or None
            drawn_contexts = self.context_pool.draw(
                need=user_input, budget_tokens=inputBudget
            )
            # B10 解法·近轮通道：短输入时任务语境经此受控召回——高门槛
            # （0.75）、[近轮相关] 标注。
            recent_contexts: List = []
            if recentBudget:
                # 无召回额度（窗口超支 → retrievalBudget 为空/非正）时近轮通道
                # 不召回——否则 draw 回落 max_tokens 会把全池吸进信封、整块
                # history 被 compress_envelope 丢弃（实测 12 条全吸 → history 空）。
                recentAnchor = self._buildRecentTurnsAnchor(window_msgs)
                if recentAnchor:
                    recent_contexts = self.context_pool.draw(
                        need=recentAnchor,
                        budget_tokens=recentBudget,
                        relevance_floor=self._RECENT_CHANNEL_FLOOR,
                        update_turn_memo=False,
                    )
            # 会话作用域隔离：旁路"历史回忆"召回同样过滤——单聊/非协作仅见 direct（仍跨普通
            # 会话召回），排除任何房间归档；群轮见 direct + 本群。chunk 归属由 metadata.session_id
            # 的 project_ 前缀判定（与长期记忆同规则）。
            from neurova.collaboration.memory_scope import filter_by_scope
            drawn_contexts = filter_by_scope(
                drawn_contexts,
                lambda c: getattr(c, "metadata", None) or {},
                collab=chat_collab,
                room_id=chat_room_id,
                channel_group=chat_channel_group,
                channel=chat_channel,
                chat_id=chat_group_id,
            )
            recent_contexts = filter_by_scope(
                recent_contexts,
                lambda c: getattr(c, "metadata", None) or {},
                collab=chat_collab,
                room_id=chat_room_id,
                channel_group=chat_channel_group,
                channel=chat_channel,
                chat_id=chat_group_id,
            )
            # B10 近轮通道只召回**任务内容**（会话/记忆/经验/工具），不召回
            # 反思与情感——它们有各自的注入与记账路径（D5 作者身份判据）；
            # 否则用户在近轮说过的教训原文会经此通道把同文反思带进视图、
            # 被记成 applied（反射记账用例的泄漏形态）。
            recent_contexts = [
                d
                for d in recent_contexts
                if getattr(d, "source", None)
                not in (ContextSource.REFLECTION, ContextSource.EMOTION)
            ]
            logger.debug("ContextPool.draw() 调取 %s 条归档", len(drawn_contexts))
            # C5：lost-in-the-middle 位置缓解（默认关）——抽屉输出序即 rank 序
            # （不造第二份打分），两端发牌把最优置首、次优置尾、最弱居中；
            # 关闭时恒等映射零漂移，缓解失败按原序装配（fail-open）。
            try:
                from neurova.context.position_strategy import (
                    applyLostInMiddleMitigation,
                    isLostInMiddleEnabled,
                )

                if isLostInMiddleEnabled():
                    drawn_contexts = applyLostInMiddleMitigation(drawn_contexts)
            except Exception:  # noqa: BLE001 - 位置缓解失败不影响装配
                logger.debug("位置缓解跳过（按原序装配）", exc_info=True)
            for ctx in drawn_contexts:
                if ctx.hash and ctx.hash in injected_hashes:
                    continue  # 已在窗口或本轮产物中，跳过避免重复
                # 池召回一律进 <history>（D4 甲案：它是原文，池内无损可再召回；
                # 按来源打标只影响行前缀，不再影响它落在哪一块）
                blocks["history"].append(f"[历史回忆] {self._historyRowBody(ctx)}")
            for ctx in recent_contexts:
                if ctx.hash and ctx.hash in injected_hashes:
                    continue  # 已在窗口或本轮产物中，跳过避免重复
                blocks["history"].append(f"[近轮相关] {self._historyRowBody(ctx)}")

            # P1-1④：记录本视图覆盖的池 chunk hash（模型请求成功后 ack 确认已读）
            self._last_view_hashes = {
                c.hash
                for c in list(drawn_contexts) + list(recent_contexts)
                if getattr(c, "hash", None)
            }

            # 4. 本轮瞬态上下文（不入池归档，紧贴当前输入）
            # Bug C-3 修复：工具执行状态注入（仅当有实际工具结果时）
            if tool_memory_result or auto_execute_result:
                import json as _json

                tool_lines = []
                if tool_memory_result:
                    if isinstance(tool_memory_result, dict):
                        if tool_memory_result.get("tool_name"):
                            tool_lines.append(f"工具: {tool_memory_result['tool_name']}")
                        if tool_memory_result.get("result"):
                            tool_lines.append(f"结果: {tool_memory_result['result']}")
                    else:
                        tool_lines.append(f"工具记忆: {tool_memory_result}")
                if auto_execute_result:
                    if isinstance(auto_execute_result, dict):
                        tool_lines.append(f"自动执行: {_json.dumps(auto_execute_result, ensure_ascii=False)}")
                    else:
                        tool_lines.append(f"自动执行: {auto_execute_result}")
                if tool_memory_context.get("tool_decision") and tool_memory_context["tool_decision"] != "do_not_execute":
                    tool_lines.append(f"决策: {tool_memory_context['tool_decision']}")
                if tool_lines:
                    blocks["tooling"].append("[工具记忆] " + " | ".join(tool_lines))

            # 情感状态（本轮瞬态 + 长期倾向/回复基调）
            if agent_emotion:
                emotion_line = f"[情感] 用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})"
                if agent_emotion.get("long_term_dominant"):
                    emotion_line += f"；长期情感倾向: {agent_emotion['long_term_dominant']}"
                if agent_emotion.get("tone") and agent_emotion.get("tone") != "neutral":
                    emotion_line += f"；建议回复基调: {agent_emotion['tone']}"
                blocks["emotion"].append(emotion_line)

            # 语音上下文（每轮瞬态）——与 <tooling> 同槽（都是"本轮环境类"注入）
            # 行的词汇不在这里重拼：唯一实现在 voice_context_module.voiceContextLines()
            # （此前池分支与候选池分支各抄一份，标签漂移只会表现为"prompt 里悄悄少一项"）
            if voice_context:
                try:
                    from neurova.voice_context_module import voiceContextLines

                    lines = voiceContextLines(voice_context)
                    if lines:
                        blocks["tooling"].append("\n".join(lines))
                except Exception as e:
                    logger.debug("语音上下文注入跳过: %s", e)

            # P1-6c：/replay 钉住视图——重放悬空轮时使用账本里的字节级原视图
            # （信封+输入），不重新推导信封：模型看到的与崩溃前一致。
            if pinned_view:
                context.append({"role": "user", "content": pinned_view})
                return await self._finishContext(context)

            # 5. 当前用户输入最后追加，确保是 LLM 看到的最后一条 user 消息
            #
            # D4 甲案前置条件 1：pool 分支接入 `compress_envelope`。不接入的话，
            # 上面七处内容只是从 system 行**换了个位置**，仍然不受任何 token
            # 预算管辖——那种半接状态比不改更糟（预算账目更难追）。
            from neurova.context.envelope import (
                build_envelope,
                build_time_block,
                compress_envelope,
            )
            envelope_blocks = {tag: "\n".join(lines) for tag, lines in blocks.items() if lines}
            if retrieval_guidance:
                # W4：歧义指引挂在注入块首（与召回行同一信封、同一额度）
                envelope_blocks["memories"] = (
                    f"{retrieval_guidance}\n{envelope_blocks['memories']}"
                    if envelope_blocks.get("memories")
                    else retrieval_guidance
                )
            envelope_blocks["time"] = build_time_block()
            _env = build_envelope(envelope_blocks)
            if _env:
                # 信封预算 = 固定部分 + 召回额度 + 召回行前缀开销，与抽屉
                # （`drawer.max_tokens`）同一份额度（单源 `_envelopeBudget`）。
                env_budget = self._envelopeBudget(window_budget, window_msgs, blocks, user_input)
                # 压缩经济性判据（Issue #289 · 002）：池分支必须与非池分支
                # 共用同一份判据与同一份读数——只接一条 = 第二形态的
                # "视图与账本不一致"。弃封读数经 `report` 出账（不再静默）。
                from neurova.context.token_estimator import estimate_tokens

                _discard_report: Dict[str, Any] = {}
                _before_tokens = estimate_tokens(_env)
                if self._poolEconomicsAllows(_env, env_budget, window_budget):
                    _env = compress_envelope(
                        _env, budget_tokens=env_budget, report=_discard_report
                    )
                    # 跨趟反馈留存：本轮实测折叠比供**下一轮**判据回读（唯一写点）。
                    # 口径与判据入参同契约（`1.0` = 压了等于没压），只是被压对象
                    # 是信封本体（池侧压缩对象即信封，非池侧是历史 —— 两者是不同
                    # 对象上的同一件事，故不并成一份读数）。
                    # 不留存则 `prior_compression_ratio` 恒为 `None` ⇒ 池侧判据
                    # 永远停在 INSUFFICIENT_DATA：开关开了也不动作，且"开了"与
                    # "关着"在读数上同形（本仓在 `success` 三态上修过的同类形态）。
                    # 尺子取自判据同一份 `estimate_tokens`，不新造第二个口径。
                    self._poolCompressionRatio = (
                        estimate_tokens(_env) / _before_tokens if _before_tokens else None
                    )
                self._poolDiscardReadout = _discard_report
            context.append(
                {"role": "user", "content": f"{_env}\n\n{user_input}" if _env else user_input}
            )

            return await self._finishContext(context)

        # 如果未启用 ContextPool，使用原有方法
        # 将所有上下文转换为 ContextInput 对象列表
        candidate_pool = []

        # 添加系统指令
        for instruction in system_instructions:
            candidate_pool.append(
                ContextInput(source=ContextSource.SYSTEM_INSTRUCTION, content=instruction)
            )

        # 添加开发者指令
        for instruction in developer_instructions:
            candidate_pool.append(
                ContextInput(source=ContextSource.DEVELOPER_INSTRUCTION, content=instruction)
            )

        # 添加用户输入
        candidate_pool.append(ContextInput(source=ContextSource.USER_INPUT, content=user_input))

        # 添加对话历史（保留 role 信息）
        for msg in conversation_context:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.CONVERSATION,
                    content=msg["content"],
                    metadata={"role": msg.get("role", "user")},
                )
            )

        # 添加记忆（W4：歧义指引挂在记忆/知识块首，与池分支同一位置）
        if retrieval_guidance:
            candidate_pool.append(
                ContextInput(source=ContextSource.MEMORY, content=retrieval_guidance)
            )
        for memory in relevant_memories or []:
            if isinstance(memory, dict):
                content = memory.get("content", str(memory))
                metadata = {k: v for k, v in memory.items() if k != "content"}
            else:
                content = str(memory)
                metadata = {}
            candidate_pool.append(
                ContextInput(source=ContextSource.MEMORY, content=content, metadata=metadata)
            )

        # 添加经验（D1 收敛：与结晶产物按内容键去重，结晶优先）
        for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
            candidate_pool.append(
                ContextInput(source=ContextSource.EXPERIENCE, content=f"{tag}{content}", priority=prio)
            )

        # 添加情感状态
        if agent_emotion:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.EMOTION,
                    content=f"用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})",
                    metadata=agent_emotion,
                )
            )

        # 添加语音上下文（与池分支同一份实现，不再重拼标签；也不再构造用不上的模块实例——
        # 那次构造会跑 EmotionModule 的导入与实例化，而实例从头到尾没被引用）
        if voice_context:
            try:
                from neurova.voice_context_module import voiceContextLines

                lines = voiceContextLines(voice_context)
                if lines:
                    candidate_pool.append(
                        ContextInput(
                            source=ContextSource.MULTIMODAL,
                            content="\n".join(lines),
                            metadata={"type": "voice_context"},
                        )
                    )
            except Exception as e:
                logger.debug("语音上下文注入跳过: %s", e)

        # 添加反思日志（非池分支：候选池自有 token 预算裁决，存全文+标题，
        # 与池归档同契约；截断只允许发生在信封渲染层）
        for log in reflection_logs:
            candidate_pool.append(
                ContextInput(
                    source=ContextSource.REFLECTION,
                    content=f"{log.get('lesson', str(log))}（{log.get('title', '')}）",
                    metadata=log,
                )
            )

        logger.debug("候选池构建完成，共 %s 个候选项", len(candidate_pool))

        # Phase 3.5: 从候选池构建上下文
        if not hasattr(self._agent, "context_builder") or self._agent.context_builder is None:
            logger.warning("context_builder 不可用，降级为简单上下文构建（保留已收集的候选上下文，避免丢失记忆/对话）")
            # Bug T-1 修复:降级路径也注入当前时间(避免 LLM 误用训练截止日期)
            # 根因修复（P2-#16）: 降级路径原先直接丢弃已构建的 candidate_pool，
            # 导致记忆/对话上下文全部丢失。此处保留候选上下文，仅丢失优先级压缩。
            fallback = [{"role": "system", "content": "\n\n".join(system_instructions)}]
            # 审计⑬：SYSTEM_INSTRUCTION 已并入上面的 system 消息、USER_INPUT
            # 由末条信封消息承载——候选池里这两类原样重发会造成双份
            for item in candidate_pool:
                if getattr(item, "source", None) in (
                    ContextSource.SYSTEM_INSTRUCTION,
                    ContextSource.USER_INPUT,
                ):
                    continue
                content = getattr(item, "content", None)
                if content:
                    fallback.append({"role": "user", "content": str(content)})
            # 批次 A：降级路径与主路径同构——候选内容以瞬态信封挂末条 user
            # 消息（免疫句/缓存语义一致），不再散落为多条裸 user 消息
            from neurova.context.envelope import (
                build_envelope as _build_envelope,
                build_time_block as _build_time_block,
            )

            _memory_lines = [
                str(item.content)
                for item in candidate_pool
                if getattr(item, "content", None) and "MEMORY" in str(getattr(item, "source", ""))
            ]
            _env = _build_envelope(
                {"memories": "\n".join(_memory_lines), "time": _build_time_block()}
                if _memory_lines
                else {"time": _build_time_block()}
            )
            fallback.append({"role": "user", "content": f"{_env}\n\n{user_input}" if _env else user_input})
            return await self._finishContext(fallback)

        context = self.context_builder.build_from_pool(
            candidate_pool,
            token_budget=TokenBudget(max_total=16000),
            conversation_history=None,
            user_input=user_input,
        )

        # Phase 4: 压缩上下文（如果需要）
        context = self.context_builder.compress_if_needed(context)

        # 审计⑦：发模型前最后一刻修复 tool 配对（injector 路径同样可能
        # 收到被剥离 tool_calls 的会话历史）
        try:
            from neurova.context.recovery import repair_tool_turns

            context = repair_tool_turns(context)
        except Exception as e:  # noqa: BLE001 - 修复故障不阻断上下文构建
            logger.debug("tool-turn 修复跳过: %s", e)

        return await self._finishContext(context)
