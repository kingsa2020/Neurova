# -*- coding: utf-8 -*-
"""ContextOrchestrator 主上下文装配。"""
from __future__ import annotations
from typing import Any, Dict, List, Optional
from neurova.context.orchestrator_reflection import dedupe_experience_sources, reflectionLessonText, select_reflection_logs
from neurova.core.logger import get_logger
logger = get_logger(__name__)

class ContextAssemblyMixin:

    async def build_context(self, user_input: str, tool_memory_result: Optional[Dict]=None, auto_execute_result: Optional[Dict]=None, tool_decision: str='do_not_execute', experience_items: Optional[list]=None, relevant_memories: Optional[list]=None, session_context: Optional[list]=None, crystallized_patterns: Optional[list]=None, voice_context: Optional[Dict]=None, citation_registry: Optional[Any]=None, chat_collab: bool=False, chat_room_id: str='', chat_channel_group: bool=False, chat_channel: str='', chat_group_id: str='', retrieval_guidance: Optional[str]=None, pinned_view: Optional[str]=None, loadout_blocks: Optional[list]=None) -> List[Dict]:
        """构建完整的 LLM 上下文（Phase 2-5）。

        A12-01：本轮会话身份写入任务级 ContextVar 覆盖（并发会话各自隔离），
        结束后复位——不再把每轮 session/scope 写到池/编排器的共享可变属性上。
        """
        from neurova.context.orchestrator_runtime import (
            _TURN_SESSION_OVERRIDE,
            _resolveTurnSessionForBuild,
        )

        turn_session = _resolveTurnSessionForBuild(self, chat_room_id)
        token = _TURN_SESSION_OVERRIDE.set(turn_session or "")
        try:
            return await self._buildContextWithTurn(
                user_input=user_input,
                tool_memory_result=tool_memory_result,
                auto_execute_result=auto_execute_result,
                tool_decision=tool_decision,
                experience_items=experience_items,
                relevant_memories=relevant_memories,
                session_context=session_context,
                crystallized_patterns=crystallized_patterns,
                voice_context=voice_context,
                citation_registry=citation_registry,
                chat_collab=chat_collab,
                chat_room_id=chat_room_id,
                chat_channel_group=chat_channel_group,
                chat_channel=chat_channel,
                chat_group_id=chat_group_id,
                retrieval_guidance=retrieval_guidance,
                pinned_view=pinned_view,
                loadout_blocks=loadout_blocks,
            )
        finally:
            _TURN_SESSION_OVERRIDE.reset(token)

    async def _buildContextWithTurn(self, user_input: str, tool_memory_result: Optional[Dict]=None, auto_execute_result: Optional[Dict]=None, tool_decision: str='do_not_execute', experience_items: Optional[list]=None, relevant_memories: Optional[list]=None, session_context: Optional[list]=None, crystallized_patterns: Optional[list]=None, voice_context: Optional[Dict]=None, citation_registry: Optional[Any]=None, chat_collab: bool=False, chat_room_id: str='', chat_channel_group: bool=False, chat_channel: str='', chat_group_id: str='', retrieval_guidance: Optional[str]=None, pinned_view: Optional[str]=None, loadout_blocks: Optional[list]=None) -> List[Dict]:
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
        try:
            from neurova.context.budget_report import noteContextTurn
            noteContextTurn(self._resolve_window_cache_key())
        except Exception:
            pass
        if session_context is not None:
            conversation_context = list(session_context)
        else:
            conversation_context = list(({'role': m['role'], 'content': m['content']} for m in self.conversation_history or []))
        from neurova.context.reflection_view import authoredTexts
        from neurova.cognitive_layers.memory_layer.freshness import applyRetractionToMemories

        relevant_memories, retraction_trace = applyRetractionToMemories(relevant_memories or [])
        try:
            slot = self._contextHealthSlot("retraction_markers")
            slot.clear()
            slot.update(retraction_trace)
            slot["last_error"] = None
        except Exception as exc:  # noqa: BLE001 - trace 写入失败不阻断装配
            logger.debug("反撤回 trace 写入跳过: %s", exc)
        # A12-01：本轮 authored/反思候选走局部变量（不再写共享属性）
        authored = authoredTexts(user_input, conversation_context)
        logger.info('[CTX_TRACE] conversation_context=%d msgs, session_context_provided=%s', len(conversation_context), bool(session_context))
        tool_memory_context = dict(tool_memory_result) if tool_memory_result else {}
        if auto_execute_result:
            tool_memory_context['auto_execute_result'] = auto_execute_result
        tool_memory_context['tool_decision'] = tool_decision
        system = await self._buildSystemSections(user_input)
        tools_desc, system_instructions, behavior_rules, developer_instructions, agent_emotion, reflection_logs, _system_assembly, reflection_selected = system
        if self.use_pool and self.context_pool:
            turn_scope = self._archivePoolInputs(conversation_context, relevant_memories, experience_items, crystallized_patterns, reflection_logs, chat_collab, chat_room_id, chat_channel_group, chat_channel, chat_group_id)
            window = await self._assemblePoolWindow(system_instructions, developer_instructions, tools_desc, behavior_rules, conversation_context, _system_assembly, turn_scope=turn_scope)
            context = window['context']
            window_msgs = window['window_msgs']
            window_budget = window['window_budget']
            _system_assembly = window['system_assembly']
            collected = self._collectPoolBlocks(window_msgs, relevant_memories, experience_items, crystallized_patterns, citation_registry, folded_hashes=window.get('folded_hashes'), loadout_blocks=loadout_blocks)
            blocks = collected['blocks']
            injected_hashes = collected['injected_hashes']
            self._drawPoolHistory(user_input, window_budget, window_msgs, blocks, injected_hashes, chat_collab, chat_room_id, chat_channel_group, chat_channel, chat_group_id)
            # P2-A 消费点：稳定工作区段进入上下文；已注入哈希跳过，不重复。
            try:
                from neurova.context.workspace_state import (
                    buildWorkspaceView,
                    stableWorkspaceLines,
                )

                workspace = buildWorkspaceView(
                    self.context_pool,
                    sessionId=self._resolveTurnSessionId(),
                    limit=100,
                )
                stableLines = stableWorkspaceLines(
                    workspace, excludeHashes=injected_hashes)
                if stableLines:
                    blocks.setdefault('memories', []).extend(stableLines)
                    injected_hashes.update(
                        str(entry.get('hash') or '')
                        for entry in workspace.get('stable') or []
                    )
                if workspace.get('conflicts'):
                    try:
                        from neurova.context.workspace_conflicts import (
                            recordWorkspaceConflicts,
                        )

                        recordWorkspaceConflicts(
                            workspace['conflicts'],
                            sessionId=self._resolveTurnSessionId(),
                        )
                    except Exception as recordError:  # noqa: BLE001
                        logger.debug('workspace 冲突落账跳过: %s', recordError)
                    blocks.setdefault('tooling', []).append(
                        "[工作区冲突] %d 组同键异内容，待裁决"
                        % len(workspace['conflicts']))
            except Exception as e:  # noqa: BLE001 - 工作区投影失败不阻断装配
                logger.debug('workspace view 注入跳过: %s', e)
            self._appendPoolEnvelope(context, blocks, user_input, voice_context, pinned_view, tool_memory_result, auto_execute_result, tool_memory_context, agent_emotion, retrieval_guidance, window_budget, window_msgs)
            return await self._finishContext(context, reflectionCandidates=reflection_selected, authoredTexts=authored)
        candidate_pool = self._buildCandidatePool(system_instructions, developer_instructions, user_input, conversation_context, retrieval_guidance, relevant_memories, experience_items, crystallized_patterns, agent_emotion, voice_context, reflection_logs, loadout_blocks=loadout_blocks)
        if not hasattr(self._agent, 'context_builder') or self._agent.context_builder is None:
            logger.warning('context_builder 不可用，降级为简单上下文构建（保留已收集的候选上下文，避免丢失记忆/对话）')
            fallback = [{'role': 'system', 'content': '\n\n'.join(system_instructions)}]
            for item in candidate_pool:
                if getattr(item, 'source', None) in (ContextSource.SYSTEM_INSTRUCTION, ContextSource.USER_INPUT):
                    continue
                content = getattr(item, 'content', None)
                if content:
                    fallback.append({'role': 'user', 'content': str(content)})
            from neurova.context.envelope import build_envelope as _build_envelope, build_time_block as _build_time_block
            _memory_lines = [str(item.content) for item in candidate_pool if getattr(item, 'content', None) and 'MEMORY' in str(getattr(item, 'source', ''))]
            _env = _build_envelope({'memories': '\n'.join(_memory_lines), 'time': _build_time_block()} if _memory_lines else {'time': _build_time_block()})
            fallback.append({'role': 'user', 'content': f'{_env}\n\n{user_input}' if _env else user_input})
            return await self._finishContext(fallback, reflectionCandidates=reflection_selected, authoredTexts=authored)
        context = self.context_builder.build_from_pool(candidate_pool, conversation_history=None, user_input=user_input)
        context = self.context_builder.compress_if_needed(context)
        try:
            from neurova.context.recovery import repair_tool_turns
            context = repair_tool_turns(context)
        except Exception as e:
            logger.debug('tool-turn 修复跳过: %s', e)
        return await self._finishContext(context, reflectionCandidates=reflection_selected, authoredTexts=authored)

    async def _buildSystemSections(self, user_input):
        tools_desc = await self.get_tools_description()
        from neurova.context.processor_pipeline import defaultSystemPipeline
        _system_assembly = defaultSystemPipeline().assemble(self)
        system_instructions = _system_assembly.instructions
        for _failure in _system_assembly.failures:
            logger.warning('系统段处理器失败(不阻断装配): %s', _failure)
        behavior_rules = list(self.config.behavior_rules or [])
        developer_instructions = list(behavior_rules)
        if tools_desc:
            developer_instructions.append(tools_desc)
        agent_emotion = self._analyze_user_emotion(user_input)
        reflection_logs: list = []
        selected = []
        try:
            selected = select_reflection_logs(self.growth_log_manager, user_input=user_input)
            if selected:
                reflection_logs = [{'id': l.id, 'lesson': reflectionLessonText(l), 'title': l.title, 'reflection_type': l.type.value, 'status': l.status.value} for l in selected]
        except Exception as e:
            logger.debug('反思日志获取跳过: %s', e)
        return (tools_desc, system_instructions, behavior_rules, developer_instructions, agent_emotion, reflection_logs, _system_assembly, list(selected))

    def _archivePoolInputs(self, conversation_context, relevant_memories, experience_items, crystallized_patterns, reflection_logs, chat_collab, chat_room_id, chat_channel_group, chat_channel, chat_group_id):
        from neurova.context_pool import ContextInput, ContextSource
        from neurova.collaboration.memory_scope import scope_tag_for_turn
        # A12-01：本轮会话/作用域只用局部变量，不写池/编排器共享属性（并发串写根因）。
        turn_collab = bool(chat_collab)
        turn_channel_group = bool(chat_channel_group)
        turn_channel = chat_channel or ''
        turn_channel_chat_id = chat_group_id or ''
        turn_room_id = chat_room_id or (self._session_id or '')
        turn_scope = scope_tag_for_turn(collab=turn_collab, room_id=turn_room_id, channel_group=turn_channel_group, channel=turn_channel, chat_id=turn_channel_chat_id)
        turn_session = self._resolveTurnSessionId()
        self._recordTurnIdentity(turn_session)
        self._retryContextAssemblies()
        with self.context_pool.archiveBatch():
            self._archive_conversation_to_pool(conversation_context, session_id=turn_session, scope=turn_scope)
            for memory in relevant_memories or []:
                if isinstance(memory, dict):
                    content = memory.get('content', str(memory))
                    mem_meta = dict(memory.get('metadata') or {}) if isinstance(memory.get('metadata'), dict) else {}
                    if memory.get('lifecycle_stage') and 'lifecycle_stage' not in mem_meta:
                        mem_meta['lifecycle_stage'] = memory.get('lifecycle_stage')
                else:
                    content = str(memory)
                    mem_meta = {}
                self.context_pool.add_context(
                    ContextInput(source=ContextSource.MEMORY, content=content, metadata=mem_meta),
                    session_id=turn_session, scope=turn_scope,
                )
            for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
                self.context_pool.add_context(
                    ContextInput(source=ContextSource.EXPERIENCE, content=f'{tag}{content}', priority=prio),
                    session_id=turn_session, scope=turn_scope,
                )
            for log in reflection_logs:
                full = f"{log.get('lesson', str(log))}（{log.get('title', '')}）"
                self.context_pool.add_context(
                    ContextInput(source=ContextSource.REFLECTION, content=full),
                    session_id=turn_session, scope=turn_scope,
                )
        return turn_scope

    async def _assemblePoolWindow(self, system_instructions, developer_instructions, tools_desc, behavior_rules, conversation_context, _system_assembly, turn_scope=None):
        context: List[Dict] = []
        for instruction in system_instructions:
            context.append({'role': 'system', 'content': instruction})
        for instruction in developer_instructions:
            context.append({'role': 'system', 'content': instruction})
        window_budget = self._effectiveWindowBudget(self._compute_window_budget(system_instructions, developer_instructions, tools_desc))
        envelope_reserve = self._ENVELOPE_MIN_TOKENS
        fold_state: Dict[str, Any] = {}
        window_msgs = await self._apply_window_budget(
            conversation_context,
            max(0, window_budget - envelope_reserve),
            cache_key=self._resolve_window_cache_key(),
            turn_scope=turn_scope,
            state=fold_state,
        )
        try:
            window_msgs = self._clear_old_tool_results(window_msgs, model_window_tokens=self._resolve_auto_compact_hard_limit())
        except Exception as e:
            logger.debug('工具结果占位清除跳过: %s', e)
        self._recordToolTurnReadout(window_msgs)
        try:
            from neurova.context.recovery import repair_tool_turns
            window_msgs = repair_tool_turns(window_msgs)
        except Exception as e:
            logger.debug('tool-turn 修复跳过: %s', e)
        self._refreshToolRows(window_msgs)
        try:
            from neurova.context.budget_report import recordContextBudget
            from neurova.context_pool import identityStrings as _identityStrings
            agent_id = _identityStrings(self._agent)[0] or 'default'
            recordContextBudget(str(agent_id or 'default'), {**_system_assembly.sections, 'behavior_rules': '\n'.join((str(x) for x in behavior_rules)), 'tools': tools_desc or ''}, messages=window_msgs, model_id=str(getattr(self.config, 'llm_model', '') or ''))
        except Exception as budget_err:
            logger.debug('常驻上下文预算记录失败: %s', budget_err)
        for msg in window_msgs:
            context.append({key: value for key, value in msg.items() if value is not None})
        return {
            'context': context,
            'window_msgs': window_msgs,
            'window_budget': window_budget,
            'system_assembly': _system_assembly,
            'folded_hashes': set(fold_state.get('folded_hashes') or ()),
        }

    def _collectPoolBlocks(self, window_msgs, relevant_memories, experience_items, crystallized_patterns, citation_registry, folded_hashes=None, loadout_blocks=None):
        from neurova.context_pool import ContextInput, ContextSource
        blocks: Dict[str, list] = {'memories': [], 'lessons': [], 'experience': [], 'emotion': [], 'tooling': [], 'history': []}
        _poolInjector = getattr(self, '_unifiedInjector', None)
        if _poolInjector is not None:
            _lessonsText = _poolInjector.buildMetacogLessons()
            if _lessonsText:
                blocks['lessons'].append(_lessonsText)
        window_hashes = {ContextInput.compute_hash(ContextSource.CONVERSATION, msg['content']) for msg in window_msgs}
        injected_hashes = set(window_hashes)
        if folded_hashes is None:
            folded_hashes = getattr(self, '_last_folded_hashes', set()) or set()
        injected_hashes |= set(folded_hashes or ())
        from neurova.cognitive_layers.memory_layer.freshness import applyRetractionMarkerToLine
        for memory in relevant_memories or []:
            content = memory.get('content', str(memory)) if isinstance(memory, dict) else str(memory)
            injected_hashes.add(ContextInput.compute_hash(ContextSource.MEMORY, content))
            try:
                from neurova.memory.citation import render_memory_line
                rendered = render_memory_line(memory, registry=citation_registry)
            except Exception:
                rendered = f'[记忆] {content}'
            rendered, _ = applyRetractionMarkerToLine(rendered, memory)
            if rendered:
                blocks['memories'].append(rendered)
        for block in loadout_blocks or []:
            text = str(block or '').strip()
            if not text:
                continue
            injected_hashes.add(ContextInput.compute_hash(ContextSource.MEMORY, text))
            blocks['memories'].append(text)
        for experience in experience_items or []:
            content = experience.get('content', str(experience)) if isinstance(experience, dict) else str(experience)
            injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, content))
            blocks['experience'].append(f'[经验] {content}')
        for pattern in crystallized_patterns or []:
            content = pattern.get('content', str(pattern)) if isinstance(pattern, dict) else str(pattern)
            crystallized_content = f'[结晶经验] {content}'
            injected_hashes.add(ContextInput.compute_hash(ContextSource.EXPERIENCE, crystallized_content))
            blocks['experience'].append(f'[经验] {crystallized_content}')
        for question in self._collect_pending_questions():
            blocks['tooling'].append(f"[待探索问题] {question['content']}")
        return {'blocks': blocks, 'injected_hashes': injected_hashes}

    def _drawPoolHistory(self, user_input, window_budget, window_msgs, blocks, injected_hashes, chat_collab, chat_room_id, chat_channel_group, chat_channel, chat_group_id):
        from neurova.context_pool import ContextInput, ContextSource
        try:
            retrievalBudget = self._retrievalBudget(window_budget, window_msgs, blocks, user_input)
        except Exception as e:
            logger.debug('draw 预算联动跳过: %s', e)
            retrievalBudget = None
        recentBudget = int(retrievalBudget * self._RECENT_CHANNEL_BUDGET_SHARE) if self._dualChannelEnabled() and retrievalBudget else 0
        inputBudget = max(0, retrievalBudget - recentBudget) or None
        drawn_contexts = self.context_pool.draw(need=user_input, budget_tokens=inputBudget)
        recent_contexts: List = []
        if recentBudget:
            recentAnchor = self._buildRecentTurnsAnchor(window_msgs)
            if recentAnchor:
                recent_contexts = self.context_pool.draw(need=recentAnchor, budget_tokens=recentBudget, relevance_floor=self._RECENT_CHANNEL_FLOOR, update_turn_memo=False)
        from neurova.collaboration.memory_scope import filter_by_scope
        drawn_contexts = filter_by_scope(drawn_contexts, lambda c: getattr(c, 'metadata', None) or {}, collab=chat_collab, room_id=chat_room_id, channel_group=chat_channel_group, channel=chat_channel, chat_id=chat_group_id)
        recent_contexts = filter_by_scope(recent_contexts, lambda c: getattr(c, 'metadata', None) or {}, collab=chat_collab, room_id=chat_room_id, channel_group=chat_channel_group, channel=chat_channel, chat_id=chat_group_id)
        recent_contexts = [d for d in recent_contexts if getattr(d, 'source', None) not in (ContextSource.REFLECTION, ContextSource.EMOTION)]
        logger.debug('ContextPool.draw() 调取 %s 条归档', len(drawn_contexts))
        try:
            from neurova.context.position_strategy import applyLostInMiddleMitigation, isLostInMiddleEnabled
            if isLostInMiddleEnabled():
                drawn_contexts = applyLostInMiddleMitigation(drawn_contexts)
        except Exception:
            logger.debug('位置缓解跳过（按原序装配）', exc_info=True)
        from neurova.cognitive_layers.memory_layer.freshness import (
            _mergeRetractionCounts,
            applyRetractionMarkerToLine,
            retractionStatusOf,
        )
        from neurova.context_pool import ContextSource
        slot = self._contextHealthSlot("retraction_markers")
        for channelPrefix, channelRows in (('[历史回忆]', drawn_contexts), ('[近轮相关]', recent_contexts)):
            for ctx in channelRows:
                if ctx.hash and ctx.hash in injected_hashes:
                    continue
                line = f'{channelPrefix} {self._historyRowBody(ctx)}'
                if getattr(ctx, 'source', None) == ContextSource.MEMORY:
                    probe = {'content': ctx.content, 'metadata': getattr(ctx, 'metadata', None) or {}}
                    status = retractionStatusOf(probe)
                    if status['status'] != 'active':
                        _mergeRetractionCounts(slot, status, dropped=False)
                    line, _ = applyRetractionMarkerToLine(line, probe)
                    if not line:
                        continue
                blocks['history'].append(line)
        self._last_view_hashes = {c.hash for c in list(drawn_contexts) + list(recent_contexts) if getattr(c, 'hash', None)}

    def _appendPoolEnvelope(self, context, blocks, user_input, voice_context, pinned_view, tool_memory_result, auto_execute_result, tool_memory_context, agent_emotion, retrieval_guidance, window_budget, window_msgs):
        if tool_memory_result or auto_execute_result:
            import json as _json
            tool_lines = []
            if tool_memory_result:
                if isinstance(tool_memory_result, dict):
                    if tool_memory_result.get('tool_name'):
                        tool_lines.append(f"工具: {tool_memory_result['tool_name']}")
                    if tool_memory_result.get('result'):
                        tool_lines.append(f"结果: {tool_memory_result['result']}")
                else:
                    tool_lines.append(f'工具记忆: {tool_memory_result}')
            if auto_execute_result:
                if isinstance(auto_execute_result, dict):
                    tool_lines.append(f'自动执行: {_json.dumps(auto_execute_result, ensure_ascii=False)}')
                else:
                    tool_lines.append(f'自动执行: {auto_execute_result}')
            if tool_memory_context.get('tool_decision') and tool_memory_context['tool_decision'] != 'do_not_execute':
                tool_lines.append(f"决策: {tool_memory_context['tool_decision']}")
            if tool_lines:
                blocks['tooling'].append('[工具记忆] ' + ' | '.join(tool_lines))
        if agent_emotion:
            emotion_line = f"[情感] 用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})"
            if agent_emotion.get('long_term_dominant'):
                emotion_line += f"；长期情感倾向: {agent_emotion['long_term_dominant']}"
            if agent_emotion.get('tone') and agent_emotion.get('tone') != 'neutral':
                emotion_line += f"；建议回复基调: {agent_emotion['tone']}"
            blocks['emotion'].append(emotion_line)
        if voice_context:
            try:
                from neurova.voice_context_module import voiceContextLines
                lines = voiceContextLines(voice_context)
                if lines:
                    blocks['tooling'].append('\n'.join(lines))
            except Exception as e:
                logger.debug('语音上下文注入跳过: %s', e)
        if pinned_view:
            context.append({'role': 'user', 'content': pinned_view})
            return
        from neurova.context.envelope import build_envelope, build_time_block, compress_envelope
        envelope_blocks = {tag: '\n'.join(lines) for tag, lines in blocks.items() if lines}
        if retrieval_guidance:
            envelope_blocks['memories'] = f"{retrieval_guidance}\n{envelope_blocks['memories']}" if envelope_blocks.get('memories') else retrieval_guidance
        envelope_blocks['time'] = build_time_block()
        _env = build_envelope(envelope_blocks)
        if _env:
            env_budget = self._envelopeBudget(window_budget, window_msgs, blocks, user_input)
            from neurova.context.token_estimator import estimate_tokens
            _discard_report: Dict[str, Any] = {}
            _before_tokens = estimate_tokens(_env)
            if self._poolEconomicsAllows(_env, env_budget, window_budget):
                _env = compress_envelope(_env, budget_tokens=env_budget, report=_discard_report)
                self._poolCompressionRatio = estimate_tokens(_env) / _before_tokens if _before_tokens else None
            self._poolDiscardReadout = _discard_report
        context.append({'role': 'user', 'content': f'{_env}\n\n{user_input}' if _env else user_input})

    def _buildCandidatePool(self, system_instructions, developer_instructions, user_input, conversation_context, retrieval_guidance, relevant_memories, experience_items, crystallized_patterns, agent_emotion, voice_context, reflection_logs, loadout_blocks=None):
        from neurova.context_pool import ContextInput, ContextSource
        candidate_pool = []
        for instruction in system_instructions:
            candidate_pool.append(ContextInput(source=ContextSource.SYSTEM_INSTRUCTION, content=instruction))
        for instruction in developer_instructions:
            candidate_pool.append(ContextInput(source=ContextSource.DEVELOPER_INSTRUCTION, content=instruction))
        candidate_pool.append(ContextInput(source=ContextSource.USER_INPUT, content=user_input))
        for msg in conversation_context:
            candidate_pool.append(ContextInput(source=ContextSource.CONVERSATION, content=msg['content'], metadata={'role': msg.get('role', 'user')}))
        if retrieval_guidance:
            candidate_pool.append(ContextInput(source=ContextSource.MEMORY, content=retrieval_guidance))
        for memory in relevant_memories or []:
            if isinstance(memory, dict):
                content = memory.get('content', str(memory))
                metadata = {k: v for k, v in memory.items() if k != 'content'}
            else:
                content = str(memory)
                metadata = {}
            candidate_pool.append(ContextInput(source=ContextSource.MEMORY, content=content, metadata=metadata))
        for block in loadout_blocks or []:
            text = str(block or '').strip()
            if text:
                candidate_pool.append(ContextInput(source=ContextSource.MEMORY, content=text, metadata={'kind': 'memory_asset'}))
        for tag, content, prio in dedupe_experience_sources(experience_items, crystallized_patterns):
            candidate_pool.append(ContextInput(source=ContextSource.EXPERIENCE, content=f'{tag}{content}', priority=prio))
        if agent_emotion:
            candidate_pool.append(ContextInput(source=ContextSource.EMOTION, content=f"用户情感: {agent_emotion.get('label', 'neutral')} (强度 {agent_emotion.get('intensity', 0.0):.2f})", metadata=agent_emotion))
        if voice_context:
            try:
                from neurova.voice_context_module import voiceContextLines
                lines = voiceContextLines(voice_context)
                if lines:
                    candidate_pool.append(ContextInput(source=ContextSource.MULTIMODAL, content='\n'.join(lines), metadata={'type': 'voice_context'}))
            except Exception as e:
                logger.debug('语音上下文注入跳过: %s', e)
        for log in reflection_logs:
            candidate_pool.append(ContextInput(source=ContextSource.REFLECTION, content=f"{log.get('lesson', str(log))}（{log.get('title', '')}）", metadata=log))
        logger.debug('候选池构建完成，共 %s 个候选项', len(candidate_pool))
        return candidate_pool
