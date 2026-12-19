# -*- coding: utf-8 -*-
"""ChatPipeline 命令、钩子、可行动性与认知安全预检。"""
import asyncio
from neurova.agent.actionability import evaluate_actionability
from neurova.agent.chat_context import ChatContext
from neurova.agent.turn_origin import is_machine_origin_value, resolve_turn_origin
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ChatPreflightMixin:
    """LLM 调用前的命令与治理预检。"""

    async def _step_pre_llm_checks(self, ctx: ChatContext):
        """命令分发（B4）、/compact 压缩命令、/review 评审命令、ToolMemory 检查、技能获取、NL 合成、可行动性门控、认知安全门"""
        # P1-4：请求级权限模式（聊天请求体传入，会话级切换入口）——最先应用
        try:
            from neurova.security.permission_mode import setRequestPermissionMode

            _reqMode = (ctx.metadata or {}).get("permission_mode")
            if _reqMode:
                setRequestPermissionMode(_reqMode)
        except Exception as mode_err:  # noqa: BLE001 - 模式面故障不阻断对话
            logger.debug("请求级权限模式应用失败（按缺省处理）: %s", mode_err)
        await self._check_replay_command(ctx)
        await self._check_user_prompt_hooks(ctx)
        await self._check_compact_command(ctx)
        await self._check_review_command(ctx)
        await self._check_command_dispatch(ctx)
        await self._check_local_computer_command(ctx)
        await self._check_tool_memory(ctx)
        await self._check_skill_acquisition(ctx)
        await self._check_nl_synthesis(ctx)
        await self._check_actionability(ctx)
        await self._check_cognitive_security(ctx)

    async def _check_replay_command(self, ctx: ChatContext):
        """/replay（P1-6 尾巴）：重放崩溃悬空轮。

        崩溃窗口 = 本轮用户消息已落盘 + 注入账本已留痕，但 assistant 回复
        未落盘。/replay 找到该悬空轮后把 ctx.user_input 改写为悬空输入、
        metadata.replay_pinned_view 带上账本里的字节级视图——后续
        build_context 直接使用钉住视图（不重新推导信封），模型看到的上下文
        与崩溃前一致；回复照常落盘，悬空轮就此闭合。

        无悬空轮 / 账本无匹配视图 → command_dispatched 短路并诚实说明。
        """
        text = (ctx.user_input or "").strip().lower()
        if text not in ("/replay", "/重放"):
            return
        try:
            recent = self.session_manager.get_recent_context(
                agent_id=self.config.agent_id,
                session_id=ctx.session_id,
                max_messages=None,
            ) or []
            lastUserIdx = None
            for i in range(len(recent) - 1, -1, -1):
                if recent[i].get("role") == "user":
                    lastUserIdx = i
                    break
            if lastUserIdx is None:
                raise ValueError("会话中没有用户消息")
            tail = recent[lastUserIdx + 1:]
            danglingInput = str(recent[lastUserIdx].get("content") or "")
            if not danglingInput or any(m.get("role") == "assistant" for m in tail):
                raise ValueError("没有待重放的悬空轮（末条 user 消息已有回复）")
            from neurova.context.injection_ledger import matchRestoredView, readInjections

            verify = matchRestoredView(ctx.session_id, danglingInput)
            if not verify.get("restore_match"):
                raise ValueError(
                    f"注入账本中没有与该悬空轮匹配的视图（restore_match={verify.get('restore_match')}）"
                )
            rows = readInjections(ctx.session_id)
            ctx.user_input = danglingInput
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["replay"] = True
            ctx.metadata["replay_pinned_view"] = rows[-1].get("content")
            logger.info(
                "/replay：重放会话 %s 的悬空轮（账本 seq=%s，%s 字符）",
                ctx.session_id, verify.get("restore_seq"), len(danglingInput),
            )
        except Exception as e:
            # 诚实短路：无可重放内容时不走 LLM
            ctx.reply = f"↩️ /replay 无法执行：{e}"
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["command_dispatched"] = True
            if callable(getattr(ctx, "event_emitter", None)):
                try:
                    ctx.event_emitter("content", ctx.reply)
                except Exception:  # noqa: BLE001 - 发射失败不影响短路
                    logger.debug("/replay 回复发射失败", exc_info=True)
            logger.info("/replay 短路: %s", e)

    def _mergeHookGuidance(self, ctx: ChatContext, retrievalGuidance: str) -> str:
        """P2-10：UserPromptSubmit 钩子的 additionalContext 并入受控指引通道。

        钩子上下文挂最前（与 W4 的「指引挂注入块首」同位，同受信封预算管辖）；
        两者都有时以换行相连；无钩子上下文时原样返回。
        """
        hookCtx = ""
        if isinstance(ctx.metadata, dict):
            hookCtx = str(ctx.metadata.get("hook_additional_context") or "")
        if not hookCtx:
            return retrievalGuidance
        if retrievalGuidance:
            return f"{hookCtx}\n{retrievalGuidance}"
        return hookCtx

    async def _check_user_prompt_hooks(self, ctx: ChatContext):
        """P2-10：UserPromptSubmit 钩子（默认关，NEUROVA_USER_PROMPT_HOOKS=1 开）。

        - decision=block → 本轮拒答（metadata.user_prompt_blocked，交
          _step_llm_call 早退，不走 LLM 不进工具链）；
        - additionalContext → metadata["hook_additional_context"]，由
          build_context 的 retrieval_guidance 通道并入（受预算管辖）。
        fail-open：钩子故障放行。
        """
        try:
            from neurova.core.hooks_engine import runUserPromptSubmitHooks

            outcomes = await asyncio.to_thread(
                runUserPromptSubmitHooks,
                {
                    "session_id": ctx.session_id,
                    "agent_id": getattr(getattr(self, "config", None), "agent_id", None),
                    "user_input": ctx.user_input,
                },
            )
            if not outcomes:
                return
            blocked = [o for o in outcomes if o.get("blocked")]
            if blocked:
                ctx.metadata = dict(ctx.metadata or {})
                ctx.metadata["user_prompt_blocked"] = True
                ctx.metadata["user_prompt_blocked_reason"] = "; ".join(
                    o.get("reason") or "blocked" for o in blocked
                )
                return
            extra = "\n".join(
                o.get("additional_context") for o in outcomes if o.get("additional_context")
            )
            if extra:
                ctx.metadata = dict(ctx.metadata or {})
                ctx.metadata["hook_additional_context"] = extra
        except Exception:  # noqa: BLE001 - 钩子故障放行
            logger.debug("UserPromptSubmit 钩子检查失败（放行）", exc_info=True)

    async def _check_actionability(self, ctx: ChatContext):
        """任务2 可行动性门控：仅当"门控开启 + 明确机器源 + 近期无人类"时置不可行标记，
        由 _step_llm_call 据此早退（不调 LLM）。默认关、fail-open；人类/存疑轮永不抑制。"""
        try:
            enabled, lookback = self._actionabilityConfig()
            if not enabled:
                return
            origin = resolve_turn_origin(ctx.metadata)
            human_recent = self._recent_human_involved(ctx, lookback)
            actionable, reason = evaluate_actionability(enabled, origin, human_recent)
            if not actionable:
                ctx.metadata = dict(ctx.metadata or {})
                ctx.metadata["actionable"] = False
                ctx.metadata["actionable_reason"] = reason
                ctx.metadata["actionable_origin"] = origin.value
                logger.info(
                    "actionability 门控：origin=%s 近期无人类介入，本轮标记不可行", origin.value
                )
        except Exception:  # noqa: BLE001 - 门控异常一律放行，不阻断对话
            logger.debug("actionability 门控检查失败（放行）", exc_info=True)

    def _recent_human_involved(self, ctx: ChatContext, lookback: int) -> bool:
        """近窗内是否有人类介入：取不到/空/含任何非机器源（含 None/unknown）→ True（放行）；
        仅当整窗均为已确认机器源才 False（方可抑制）。缺 origin 一律按人类计，绝不误吞。"""
        try:
            origins = self.session_manager.get_recent_origins(
                agent_id=getattr(getattr(self, "config", None), "agent_id", None),
                session_id=ctx.session_id,
                max_messages=lookback,
            )
        except Exception:  # noqa: BLE001 - 历史不可用 → 保守放行
            return True
        if not origins:
            return True
        for o in origins:
            if not is_machine_origin_value(o):
                return True
        return False

    async def _check_cognitive_security(self, ctx: ChatContext):
        """认知安全门（C1 接线）：输入面注入/敏感信息读数。默认观察态——只记
        读数进 ctx.metadata，不阻断；enforce 态对不安全输入置
        cognitive_security_blocked，交 _step_llm_call 早退诚实拒答。
        fail-open：门自身故障放行，绝不因安全面异常吞掉对话轮。"""
        try:
            from neurova.security.cognitive_security_gate import runInputSafetyGate

            reading = runInputSafetyGate(ctx.user_input or "")
            if reading is None:
                return
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["cognitive_security"] = reading
            if reading.get("mode") == "enforce" and not reading.get("is_safe", True):
                ctx.metadata["cognitive_security_blocked"] = True
        except Exception:  # noqa: BLE001 - 安全面读数失败不阻断对话（fail-open）
            logger.debug("认知安全门检查失败（放行）", exc_info=True)

    async def _check_review_command(self, ctx: ChatContext):
        """/review 受限评审子会话命令（P1-8 命令面，交互契约与 /compact 同构）。

        /review           → 以最近会话历史（≤12 条）为评审对象
        /review <内容>    → 直接评审给定 diff/文本
        run_review 禁工具禁网、结构化 findings；异常回落正常 LLM 流程。
        """
        from neurova.agent.review_command import extract_review_target

        target_arg = extract_review_target(ctx.user_input or "")
        if target_arg is None:
            return
        # 命令回复不经 LLM：SSE 客户端靠 emitter 的 chunk 事件看到回复（同 /compact）
        if ctx.event_emitter is None and isinstance(ctx.metadata, dict):
            candidate = ctx.metadata.get("event_emitter")
            if callable(candidate):
                ctx.event_emitter = candidate
        try:
            from neurova.agent.review import run_review
            from neurova.agent.review_command import build_history_target

            if target_arg:
                target = target_arg[:24000]
            else:
                session_id = ctx.session_id or "default"
                history = self.session_manager.get_recent_context(
                    agent_id=self.config.agent_id,
                    session_id=session_id,
                    max_messages=12,
                )
                target = build_history_target(history or [])
            if not target.strip():
                ctx.reply = (
                    "🔍 /review：会话内容为空。请在命令后附上要评审的内容，"
                    "例如：/review <diff 或文本>"
                )
            else:
                logger.info("/review 命令: session=%s target=%d chars", ctx.session_id, len(target))
                llm = getattr(self._agent, "llm_client", None)
                result = await run_review(
                    lambda messages: llm.chat(messages), target
                )
                from neurova.agent.review_command import format_review_reply

                ctx.reply = format_review_reply(result)
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["command_dispatched"] = True
            if callable(getattr(ctx, "event_emitter", None)):
                try:
                    ctx.event_emitter("content", ctx.reply)
                except Exception:  # noqa: BLE001
                    logger.debug("/review 回复发射失败", exc_info=True)
        except Exception as e:  # noqa: BLE001 - 命令失败回落 LLM 流程
            logger.warning("/review 命令失败（回落 LLM 流程）: %s", e)

    async def _check_compact_command(self, ctx: ChatContext):
        """/compact 手动压缩命令：不调 LLM 正文轮，直接折叠
        会话窗口老消息为摘要（经 ContextOrchestrator 的预算切分+摘要桥），
        报告折叠统计后经 B4 同款 command_dispatched 短路 LLM。
        异常不崩轮——回落正常 LLM 流程。
        """
        text = (ctx.user_input or "").strip().lower()
        if text.split(None, 1)[0] not in ("/compact", "/压缩") if text else True:
            return
        # event_emitter 提前提取：命令回复不经 LLM，无 content 事件——
        # SSE 客户端靠 emitter 的 chunk 事件看到回复（AGENT_REPLY 只广播 WS）
        if ctx.event_emitter is None and isinstance(ctx.metadata, dict):
            candidate = ctx.metadata.get("event_emitter")
            if callable(candidate):
                ctx.event_emitter = candidate
        try:
            session_id = ctx.session_id or "default"
            full_history = self.session_manager.get_recent_context(
                agent_id=self.config.agent_id,
                session_id=session_id,
                max_messages=None,
            )
            stats = await self.context_orchestrator.manual_compact(full_history or [])
            if stats.get("compacted"):
                ctx.reply = (
                    f"📦 上下文已压缩：折叠 {stats.get('folded', 0)} 条早期消息"
                    f"（估算 {stats.get('tokens_before', 0)} → {stats.get('tokens_after', 0)} tokens）。"
                    "摘要将在后续每轮注入视图；原始对话已完整归档，可随时检索回忆（零丢失）。"
                )
            else:
                reason = stats.get("reason")
                ctx.reply = (
                    "📦 上下文无需压缩：会话历史为空。"
                    if reason == "empty_history"
                    else "📦 上下文无需压缩：当前会话窗口在预算内，未做折叠。"
                )
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["command_dispatched"] = True
            # 命令回复直达 SSE 客户端（无 LLM content 事件可转发）；
            # emitter 契约 = _emit(kind, data) 双参（console 端点定义）
            if callable(getattr(ctx, "event_emitter", None)):
                try:
                    ctx.event_emitter("content", ctx.reply)
                except Exception:  # noqa: BLE001 - 发射失败不影响回复落盘
                    logger.debug("/compact 回复发射失败", exc_info=True)
            logger.info("/compact 命令完成: session=%s stats=%s", session_id, stats)
        except Exception as e:  # noqa: BLE001 - 命令失败回落 LLM 流程
            logger.warning("/compact 命令失败（回落 LLM 流程）: %s", e)

    async def _check_command_dispatch(self, ctx: ChatContext):
        """B4（P2）command-dispatch：技能声明直达工具时的低延迟高确定性路径。

        /<技能名> <原始参数> → 直接执行映射工具（走 tool_executor 正常管道，
        治理预检/审批全链路生效）→ 结果直接作为回复，跳过 LLM 决策。
        生态条件：env NEUROVA_SKILL_COMMAND_DISPATCH=1（默认关——新增交互面）；
        技能 config.command_dispatch = {"tool": "工具名", "params": {静态参数}}。
        """
        import os as _os

        if _os.environ.get("NEUROVA_SKILL_COMMAND_DISPATCH") != "1":
            return
        text = (ctx.user_input or "").strip()
        if not text.startswith("/"):
            return
        try:
            parts = text[1:].split(None, 1)
            if not parts:
                return
            skill_name, raw_args = parts[0], (parts[1] if len(parts) > 1 else "")
            registry = getattr(self._agent, "_skill_registry", None)
            if registry is None or not getattr(registry, "has_skill", lambda _n: False)(skill_name):
                return
            raw = registry.get_skill(skill_name)
            if raw is None:
                return
            from neurova.skill_system.compat import unpack_skill

            skill = unpack_skill(raw)
            if isinstance(skill, tuple):
                skill = skill[0]
            dispatch = (getattr(skill, "config", {}) or {}).get("command_dispatch") or {}
            tool_name = dispatch.get("tool")
            if not tool_name:
                return  # 未声明直达映射的技能照常走 LLM

            tool_params = dict(dispatch.get("params") or {})
            if raw_args:
                tool_params.setdefault("input", raw_args)
            logger.info("B4 命令分发: /%s → 直达工具 %s", skill_name, tool_name)

            result = await self.tool_executor.execute(tool_name, tool_params)
            summary = result.get("result") if isinstance(result, dict) else None
            if summary is None:
                summary = result.get("content") if isinstance(result, dict) else None
            if summary is None:
                summary = result
            _nl = chr(10)
            if isinstance(summary, str):
                ctx.reply = "⚡ 命令分发 /" + skill_name + " → " + tool_name + _nl + str(summary)[:2000]
            else:
                import json as _json

                ctx.reply = (
                    "⚡ 命令分发 /" + skill_name + " → " + tool_name + _nl
                    + "```json" + _nl
                    + _json.dumps(summary, ensure_ascii=False, default=str)[:2000]
                    + _nl + "```"
                )
            ctx.metadata = dict(ctx.metadata or {})
            ctx.metadata["command_dispatched"] = True
        except Exception as e:
            logger.warning("命令分发失败（回落 LLM 流程）: %s", e)

    async def _check_local_computer_command(self, ctx: ChatContext):
        """B1：本地零模型电脑命令（输入边界自动拦截）。

        命中白名单（scroll/zoom/tab/按键/type/wait，见 `fast_commands.parseFastCommand`）
        → 经同一 `validateFastPlan`/`DesktopAuthorizer`/`SharedStepExecutor` 执行并
        `command_dispatched` 短路 LLM；未命中原样进入模型路径。`NEUROVA_CU_LOCAL_COMMANDS=off`
        回退不拦截；无 executor 时不误伤，命中后的执行异常如实回执不静默吞掉。
        """
        if isinstance(ctx.metadata, dict) and (
            ctx.metadata.get("command_dispatched") or ctx.metadata.get("user_prompt_blocked")
        ):
            return
        try:
            from neurova.computer_use import fast_commands

            if not fast_commands.localCommandsEnabled():
                return
            executor = getattr(self._agent, "tool_executor", None)
            if executor is None:
                executor = getattr(self, "tool_executor", None)
            if executor is None:
                return
            try:
                from neurova.auth.user_group_model import currentUserTenantId

                tenant = str(currentUserTenantId() or "")
            except Exception:  # noqa: BLE001 - 租户读不到按空租户（授权器仍按当前身份）
                tenant = ""
            meta = ctx.metadata if isinstance(ctx.metadata, dict) else {}
            result = await fast_commands.executeLocalCommand(
                executor,
                ctx.user_input or "",
                tenantId=tenant,
                sessionKey=str(ctx.session_id or ""),
                source=str(meta.get("source_channel") or meta.get("channel") or "chat"),
            )
            if result is None:
                return  # 未命中：原路径不动
            if ctx.event_emitter is None and callable(meta.get("event_emitter")):
                ctx.event_emitter = meta.get("event_emitter")
            ctx.reply = fast_commands.formatLocalCommandReply(result, ctx.user_input or "")
            ctx.metadata = dict(meta)
            ctx.metadata["command_dispatched"] = True
            anchor = result.get("anchor") if isinstance(result.get("anchor"), dict) else {}
            ctx.metadata["local_computer_command"] = {
                "text": str(ctx.user_input or "").strip(),
                "success": bool(result.get("success")),
                "batch_effect": result.get("batch_effect"),
                "completion": result.get("completion"),
                "stop_reason": result.get("stop_reason") or "",
                "action_result": (anchor or {}).get("action_result"),
                "source": meta.get("source_channel") or "chat",
            }
            if callable(getattr(ctx, "event_emitter", None)):
                try:
                    ctx.event_emitter("content", ctx.reply)
                except Exception:  # noqa: BLE001 - 发射失败不影响落盘
                    logger.debug("本地命令回复发射失败", exc_info=True)
            logger.info(
                "本地零模型电脑命令已执行: session=%s input=%r completion=%s",
                ctx.session_id, str(ctx.user_input or "").strip()[:40], result.get("completion"),
            )
        except Exception as e:  # noqa: BLE001 - 命令层异常不崩轮，回落模型路径
            logger.warning("本地零模型电脑命令失败（回落 LLM 流程）: %s", e)
