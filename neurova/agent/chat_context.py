# -*- coding: utf-8 -*-
"""ChatPipeline 的轮次上下文契约。"""
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class ChatContext:
    """对话上下文，贯穿整个管线"""

    user_input: str
    stream: bool = False
    save_memory: bool = True
    #: 本轮 user 消息是否已在 LLM 之前落盘（见 `_step_persist_user_early`）。
    #: 回合末那一次写据此只补 assistant——同一条用户消息落两遍，历史里会长出
    #: 一个重复气泡，且 usage 记账重复。
    user_message_persisted: bool = False
    # 后处理是否已经跑过（失败落点据此决定要不要补写）：True 一置，本轮的会话
    # 落点已由 `_step_save_session` 负责，失败路径不得再写第二条 assistant。
    post_chat_ran: bool = False
    #: 本轮流式工具结果是否已成功广播且无失败（聚合 AGENT_TOOL_RESULT 兜底据此
    #: 决定是否抑制；回合级字段，避免同 agent 并发回合的实例属性串扰）。
    sync_tool_events_emitted: bool = False
    #: 本轮流式工具结果广播是否出现过失败；一次失败即不再抑制聚合兜底。
    sync_tool_events_failed: bool = False
    session_id: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    # A09-02：调用方附加的系统提示（AIGC/neurflow 的领域角色指令）；
    # 由 `_step_retrieve_and_build_context` 单点并入首条 system 消息。
    system_prompt: Optional[str] = None
    enable_tts: bool = False
    # [蜂群流式] 可选事件发射器 (event_type, data) -> None：
    # 流式路径每收到 content/reasoning chunk 时回调，供 SwarmManager
    # 转发 SUBAGENT_CHUNK 事件；不影响聚合返回值
    event_emitter: Optional[Callable] = None

    # 中间状态
    tool_memory_result: Optional[Dict] = None
    tool_decision: str = "do_not_execute"
    auto_execute_result: Optional[Dict] = None
    session_context: Optional[List[Dict]] = None
    relevant_memories: List = field(default_factory=list)
    experience_items: List = field(default_factory=list)
    crystallized_patterns: List = field(default_factory=list)
    context: List[Dict] = field(default_factory=list)
    trace_id: Optional[str] = None
    # BUG AUDIT A-12: 推理链追踪（ReasoningTraceManager）曾直接覆写 ctx.trace_id，
    # 与轨迹记录器（TrajectoryRecorder）共用同一字段 → 轨迹事件归因到错误的 trace、
    # 原轨迹无法正常结束。拆分为独立字段。
    reasoning_trace_id: Optional[str] = None
    reply: Optional[str] = None
    execution_completed: bool = False  # Only a verified protocol terminal stop counts.
    caller_provided_history: bool = False
    # P0#5：本轮引用句柄表（CitationRegistry）——本轮检索证据的
    # 资格边界：注入时压缩 UUID→m/k 句柄，回复解码只认本轮注册的引用
    citation_registry: Optional[Any] = None
    # P1-10 写入围栏: turn 开始时 claim 的写入权属凭证（FenceClaim），
    # 沉淀到 update_history/save_to_session 的写前断言；None = 未参与围栏
    writer_claim: Optional[Any] = None

    # 结果
    result: Optional[Dict] = None
