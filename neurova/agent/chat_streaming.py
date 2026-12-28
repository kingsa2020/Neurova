# -*- coding: utf-8 -*-
"""ChatPipeline Agent Loop 流式事件与引用缓冲。"""
from typing import List, Optional

from neurova.agent.chat_context import ChatContext
from neurova.agent.chat_llm import _recordFinishOutcome, _recordFinishReason
from neurova.agent.gates import terminationNotice
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ChatStreamingMixin:
    """流式内容、状态、工具与门控终止事件。"""

    async def _emitStreamSync(self, ctx: ChatContext, kind: str, data) -> None:
        """把流式过程投影为会话同步事件（仅 metadata.emit_session_sync 开启时）。"""
        metadata = ctx.metadata if isinstance(ctx.metadata, dict) else {}
        if not metadata.get("emit_session_sync"):
            return
        try:
            from neurova.sync.session_sync_manager import EventType

            if kind == "content":
                text = str(data or "")
                if text:
                    await self._sync_event(ctx, EventType.AGENT_STREAM_CHUNK, {"content": text})
                return
            if kind == "reasoning":
                text = str(data or "")
                if text:
                    await self._sync_event(
                        ctx, EventType.AGENT_THINKING,
                        {"stage": "reasoning", "content": text},
                    )
                return
            if kind == "tool_call":
                from neurova.agent.stream_sync_events import buildToolCallPayload

                payload = buildToolCallPayload(data)
                if payload:
                    await self._sync_event(ctx, EventType.AGENT_TOOL_CALL, payload)
                return
            if kind == "tool_result":
                from neurova.agent.stream_sync_events import buildToolResultPayload

                payload = buildToolResultPayload(data)
                if payload:
                    synced = await self._sync_event(ctx, EventType.AGENT_TOOL_RESULT, payload)
                    if synced:
                        # 失败过的回合不再抑制聚合兜底（哪怕后续某条成功）。
                        if not ctx.sync_tool_events_failed:
                            ctx.sync_tool_events_emitted = True
                    else:
                        ctx.sync_tool_events_failed = True
        except Exception as exc:  # noqa: BLE001 - 观察面失败不影响对话主流程
            logger.debug("session sync 流式事件转发失败: %s", exc)

    async def _call_loop_stream(self, ctx: ChatContext, tools_for_llm: Optional[List]) -> str:
        """流式调用 Agent Loop。

        Bug N-6 修复: 原 else 分支 `reply_parts.append(str(event))` 把所有非
        content 事件（reasoning/tool_call/tool_result/done）的字典字符串表示
        拼入回复，污染最终文本，导致 execute_text_tool_calls 在污染文本上跑正则。

        修复: 仅 content 事件的 data 进入回复；其他事件是元数据（思考过程、
        工具调用、工具结果、完成信号），不属于回复文本，跳过即可。done 事件的
        reply 字段是完整回复的快照，可作为空回复时的兜底。

        C1 修复: 原生 function-calling 模式的 tool_call/tool_result 事件原先被
        完全丢弃，导致 _collect_tool_messages() 在原生模式下返回空、
        AGENT_TOOL_RESULT 事件不携带工具消息。现将这两类事件接入
        _tool_messages_list（与文本模式工具调用写入同一列表），保持 N-6 修复
        （不入回复文本）不变。
        """
        reply_parts = []
        gateTerminations: list[tuple[str, str]] = []  # (原因, 并入正文的交代)
        # Bug V2-6 修复:predict_step 是 async def,返回 coroutine。
        # 原代码 `gen = self.loop.predict_step(...)` 缺 await,对 coroutine
        # 迭代会抛 TypeError: 'coroutine' object is not async iterable。
        gen = await self.loop.predict_step(
            messages=ctx.context, tools=tools_for_llm, stream=True,
            thinking_effort=self._effort_of(ctx),
            thinking_enabled=self._thinking_flag_of(ctx),
            thinking_budget=self._thinking_budget_of(ctx),
        )

        # P2（loop 对照 #3）：取消流快照——用户中断/掉线时，已流式产出的部分正文
        # 随失败轮落点进会话盘（此前盘上只有一句"本轮被中止"，用户已看到的
        # 半截回复在会话记录里查无此据）。仅在异常/取消路径记录，正常收尾零开销。
        async def _cancelSnapshotIter():
            try:
                async for _ev in gen:
                    yield _ev
            except BaseException:
                try:
                    ctx.partial_reply = "".join(reply_parts)
                except Exception:  # noqa: BLE001 - 快照失败不影响取消语义
                    pass
                raise

        emitter = ctx.event_emitter
        # ④流式 citation 缓冲：仅本轮注册过句柄时启用——
        # 用户可见流不跨分片露半截标记；reply_parts 仍存原文（定稿 decode 同源，
        # 持久化/重放不受影响）。无句柄轮次逐字节走旧路径（零回归）。
        cit_buf = None
        _cit_reg = getattr(ctx, "citation_registry", None)
        if emitter is not None and _cit_reg is not None and not _cit_reg.is_empty():
            from neurova.memory.citation import StreamCitationBuffer

            cit_buf = StreamCitationBuffer(_cit_reg)
        async for event in _cancelSnapshotIter():
            if not isinstance(event, dict):
                continue
            etype = event.get("type")
            if etype == "content":
                _raw = event.get("data", "")
                reply_parts.append(_raw)
                _out = cit_buf.feed(_raw) if cit_buf else _raw
                # [蜂群流式] 转发 chunk 给事件发射器（如 SwarmManager）
                if emitter is not None and _out:
                    try:
                        emitter("content", _out)
                    except Exception as e:  # noqa: BLE001 - 发射失败不影响主流程
                        logger.debug("event_emitter 回调失败: %s", e)
                if _out:
                    await self._emitStreamSync(ctx, "content", _out)
            elif etype == "done":
                _recordFinishOutcome(event.get("finish_reason"))
                _recordFinishReason(ctx, event.get("finish_reason"))
                ctx.execution_completed = event.get("finish_reason") in {"stop", "end_turn"}
                # done 事件携带完整回复快照，仅在未累积到 content 时兜底
                if not reply_parts and event.get("reply"):
                    reply_parts.append(event["reply"])
                # 流式 usage 入账已于 2026-09-02 下沉到 MultiModelLLMClient.chat_stream
                # （统一记录 model/provider/调用次数，此处再记会与调用层双计）。
            elif etype == "reasoning":
                # [蜂群流式] reasoning chunk 同样转发
                _reasoning = event.get("data", "")
                if emitter is not None:
                    try:
                        emitter("reasoning", _reasoning)
                    except Exception as e:  # noqa: BLE001 - 发射失败不影响主流程
                        logger.debug("event_emitter 回调失败: %s", e)
                await self._emitStreamSync(ctx, "reasoning", _reasoning)
            elif etype == "retry_status":
                # 429 重试/切换倒计时事件：reset=
                # 半截回复作废（清空 reply_parts，防重复拼接）；经 emitter
                # 转发需 emit_status_events 门控（蜂群子 Agent 纯文本流不透传）
                _retry_data = event.get("data") or {}
                if _retry_data.get("reset"):
                    reply_parts.clear()
                if (
                    emitter is not None
                    and isinstance(ctx.metadata, dict)
                    and ctx.metadata.get("emit_status_events")
                ):
                    try:
                        emitter("retry", _retry_data)
                    except Exception as e:  # noqa: BLE001 - 发射失败不影响主流程
                        logger.debug("event_emitter 转发 retry 失败: %s", e)
            elif etype == "stream_status":
                # 上游静默事件（网关长时间零字节）：同一道 emit_status_events 门。
                # 不可见就是事故的体感——日志里 60/120/180/240s 全留过痕，前端只有转圈。
                if (
                    emitter is not None
                    and isinstance(ctx.metadata, dict)
                    and ctx.metadata.get("emit_status_events")
                ):
                    try:
                        emitter("upstream_status", event.get("data") or {})
                    except Exception as e:  # noqa: BLE001 - 发射失败不影响主流程
                        logger.debug("event_emitter 转发 upstream_status 失败: %s", e)
            elif etype == "gate_terminate":
                # 门控终止的**唯一消费点**：记下原因，收尾时并入正文。
                # 改前这个事件在全仓零读者——环侧写了、管道不认，于是"恰好一个 done"
                # 在工具轮终止那条路上也不成立，正文停在半截且无人交代为什么停。
                _reason = (event.get("reason") or "").strip()
                if _reason:
                    gateTerminations.append((_reason, terminationNotice(
                        event.get("gate") or "", _reason
                    )))
            elif etype in ("tool_call", "tool_result"):
                # 工具事件的取证记录由执行链自己落（`loops/base.py` 的
                # `handle_tool_calls` 经 `append_tool_messages` 写入扁平记录）。
                # 这里只做传输：转发 SSE / 蜂群流。曾经此处把事件原样并入取证源，
                # 导致同一列表里出现 `{type, data}` 包装条目——`turn_state` 读不到
                # `tool_name`、`post_chat` 读出 `unknown`，成败与工具名一起失真。
                # [真流式] 仅当调用方显式开启 emit_tool_events（console SSE 桥接）
                # 时才转发工具事件；默认关闭——该通道同时服务蜂群子 Agent
                # 逐 token 流，需保持纯文本契约（见 test_chat_stream_events）
                _tool_data = event.get("data")
                # Web 观察面：工具开始/结果先于定稿到达会话订阅者，独立于 emitter 门
                await self._emitStreamSync(ctx, etype, _tool_data)
                if (
                    emitter is not None
                    and isinstance(ctx.metadata, dict)
                    and ctx.metadata.get("emit_tool_events")
                ):
                    try:
                        _e2_data = _tool_data
                        if etype == "tool_result" and isinstance(_e2_data, dict):
                            # E2：流式工具结果出口同样过隐私门控（与 AGENT_TOOL_RESULT 同源）
                            from neurova.security.privacy_gate import redact_tool_messages_for_channel

                            _e2_data = redact_tool_messages_for_channel([_e2_data])[0]
                        emitter(etype, _e2_data)
                    except Exception as e:  # noqa: BLE001 - 发射失败不影响主流程
                        logger.debug("event_emitter 转发 %s 失败: %s", etype, e)
            # reasoning 等其他元数据事件不入回复
        if cit_buf is not None and emitter is not None:
            try:
                _tail = cit_buf.flush()
                if _tail:
                    emitter("content", _tail)
                    await self._emitStreamSync(ctx, "content", _tail)
            except Exception:  # noqa: BLE001
                logger.debug("citation 缓冲结清失败", exc_info=True)
        body = "".join(reply_parts)
        for _reason, _notice in gateTerminations:
            if _reason in body:
                continue  # 幂等：原因已在正文里就不写第二遍
            body += _notice
            if emitter is not None:
                try:
                    emitter("content", _notice)
                except Exception:  # noqa: BLE001 - 交代发不出去也不该打断收尾
                    logger.debug("门控终止说明转发失败", exc_info=True)
            await self._emitStreamSync(ctx, "content", _notice)
        return body
