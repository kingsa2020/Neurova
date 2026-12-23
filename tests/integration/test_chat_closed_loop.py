"""
会话闭环修复测试 — TDD Tracer Bullet

测试目标（5个断裂点）：
  GAP-3: MemCore.save_to_session() 方法存在且正确委托给 session_manager
  GAP-1: build_context() 接收并注入 session_context
  GAP-2: chat() 主路径调用 _update_history()
  GAP-4: route_chat() 传递 session_id
  GAP-5: 经验记录一轮延迟 — 设计意图，不修
"""

import pytest
import tempfile
import shutil
import os
from pathlib import Path
from unittest.mock import Mock, AsyncMock, patch, PropertyMock


# ══════════════════════════════════════════════════════════════
# GAP-3: MemCore.save_to_session() 应当存在（致命 bug）
# ══════════════════════════════════════════════════════════════

class TestGap3MemCoreSaveToSession:
    """GAP-3: MemCore 缺少 save_to_session 方法"""

    def test_mem_core_has_save_to_session(self):
        """MemCore 应该有 save_to_session 方法"""
        from neurova.mem_core import MemCore

        mock_agent = Mock()
        mock_agent.config = Mock()
        mock_agent.config.agent_id = "test_agent"

        mem_core = MemCore(mock_agent)

        assert hasattr(mem_core, 'save_to_session'), \
            "GAP-3 未修复: MemCore 缺少 save_to_session 方法"

    def test_save_to_session_delegates_to_session_manager(self):
        """save_to_session 应该委托给 session_manager.add_message()"""
        from neurova.mem_core import MemCore

        # 准备 mock session_manager
        mock_session_mgr = Mock()
        mock_session_mgr.add_message.return_value = "test_agent_sess1_2026-06-02"

        mock_agent = Mock()
        mock_agent.config = Mock()
        mock_agent.config.agent_id = "test_agent"
        mock_agent.session_manager = mock_session_mgr

        mem_core = MemCore(mock_agent)

        # 执行
        result = mem_core.save_to_session(
            user_input="你好",
            reply="你好！有什么可以帮助你的？",
            session_id="sess1",
            metadata={"attachment_ids": ["f1"]},
            assistant_metadata={"reasoning_content": "..."},
        )

        # 验证委托调用
        mock_session_mgr.add_message.assert_called_once_with(
            agent_id="test_agent",
            session_id="sess1",
            user_content="你好",
            assistant_content="你好！有什么可以帮助你的？",
            metadata={"attachment_ids": ["f1"]},
            assistant_metadata={"reasoning_content": "..."},
            writer_claim=None,
            user_id="",
            title="",
        )
        assert result == "test_agent_sess1_2026-06-02"

    def test_save_to_session_generates_session_id_when_none(self):
        """当 session_id 为 None 时，应自动生成"""
        from neurova.mem_core import MemCore

        mock_session_mgr = Mock()
        mock_session_mgr.add_message.return_value = "test_agent_auto-gen_2026-06-02"

        mock_agent = Mock()
        mock_agent.config = Mock()
        mock_agent.config.agent_id = "test_agent"
        mock_agent.session_manager = mock_session_mgr

        mem_core = MemCore(mock_agent)

        result = mem_core.save_to_session(
            user_input="hello",
            reply="hi",
            session_id=None,
        )

        # 验证传入了非空 session_id
        call_args = mock_session_mgr.add_message.call_args
        passed_session_id = call_args.kwargs.get("session_id")
        assert passed_session_id is not None, "session_id 不应为 None"
        assert len(passed_session_id) > 0, "session_id 不应为空"


# ══════════════════════════════════════════════════════════════
# GAP-1: session_context 应传入 build_context()
# ══════════════════════════════════════════════════════════════

class TestGap1SessionContextInjection:
    """GAP-1: build_context() 调用缺少 session_context 参数"""

    def test_build_context_accepts_session_context(self):
        """build_context() 应该接受 session_context 参数"""
        from neurova.context.orchestrator import ContextOrchestrator
        import inspect

        sig = inspect.signature(ContextOrchestrator.build_context)
        assert 'session_context' in sig.parameters, \
            "GAP-1 前置: build_context() 缺少 session_context 参数"

    @pytest.mark.asyncio
    async def test_session_context_injected_into_conversation(self):
        """session_context 在装配路径中被优先作为 conversation_context 来源。"""
        import inspect
        from neurova.context.orchestrator import ContextOrchestrator

        source = inspect.getsource(ContextOrchestrator._buildContextWithTurn)
        assert "if session_context is not None:" in source, (
            "build_context 未接收 session_context 分支"
        )
        assert "conversation_context = list(session_context)" in source, (
            "session_context 未被替换/合并进 conversation_context"
        )
        sig = inspect.signature(ContextOrchestrator.build_context)
        assert "session_context" in sig.parameters


# ══════════════════════════════════════════════════════════════
# GAP-2: _update_history() 应在主路径调用
# ══════════════════════════════════════════════════════════════

class TestGap2ConversationHistoryUpdate:
    """GAP-2: chat() 主路径不更新 conversation_history"""

    def test_update_history_exists_and_works(self):
        """_update_history 方法应该存在且委托正确"""
        from neurova.mem_core import MemCore
        from neurova.conversation_context import ConversationContext

        mock_agent = Mock()
        mock_agent.config = Mock()
        mock_agent.config.agent_id = "test_agent"
        # D3 修复: update_history 不再有 fallback,必须显式注入 ConversationContext
        mock_agent._conversation_context = ConversationContext(max_messages=100)
        mem_core = MemCore(mock_agent)

        assert hasattr(mem_core, 'update_history'), \
            "MemCore 缺少 update_history 方法"

        mem_core.conversation_history = []
        mem_core.update_history("user msg", "agent reply")

        assert len(mem_core.conversation_history) == 2
        assert mem_core.conversation_history[0]["role"] == "user"
        assert mem_core.conversation_history[1]["role"] == "assistant"


# ══════════════════════════════════════════════════════════════
# GAP-4: route_chat() 应传递 session_id
# ══════════════════════════════════════════════════════════════

class TestGap4RouteChatSessionId:
    """GAP-4: route_chat 请求/待跑载荷必须保留 session_id"""

    def test_route_chat_has_session_id_field(self):
        """请求模型与 v1 待跑载荷往返均保留 session_id。"""
        from neurova.api.endpoints.chat import (
            ChatRequest,
            turnPayloadForV1,
            turnRequestFromPayload,
        )

        request = ChatRequest(message="hello", session_id="sess-closed-loop")
        assert request.session_id == "sess-closed-loop"
        payload = turnPayloadForV1(request, entry="v1", sessionId="sess-closed-loop")
        assert payload["session_id"] == "sess-closed-loop"
        rebuilt = turnRequestFromPayload(payload)
        assert rebuilt.session_id == "sess-closed-loop", (
            "待跑载荷重建后 session_id 丢失，续跑会掉进共享泳道"
        )


# ══════════════════════════════════════════════════════════════
# 集成验证：完整闭环
# ══════════════════════════════════════════════════════════════

class TestClosedLoopIntegration:
    """验证修复后的完整闭环"""

    def test_mem_core_complete_api_surface(self):
        """MemCore 应该暴露完整的会话 API"""
        from neurova.mem_core import MemCore

        required_methods = [
            'save_conversation_memory',
            'update_history',
            'save_to_session',      # GAP-3 新增
            'update_memory_temperature',
            'get_memory_stats',
            'retrieve_memories',
        ]

        mock_agent = Mock()
        mock_agent.config = Mock()
        mock_agent.config.agent_id = "test_agent"
        mem_core = MemCore(mock_agent)

        for method in required_methods:
            assert hasattr(mem_core, method), \
                f"MemCore 缺少必需方法: {method}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
