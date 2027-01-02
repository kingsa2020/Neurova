# -*- coding: utf-8 -*-
"""ChatPipeline 属性代理 mixin：只读访问 agent_ref 上的配置与深度模块实例。"""

from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ChatAccessorMixin:
    # ---- 属性代理 ----
    @property
    def config(self):
        return self._agent.config

    @property
    def memory_agent(self):
        return self._agent.memory_agent

    @property
    def context_orchestrator(self):
        return self._agent.context_orchestrator

    @property
    def tool_memory(self):
        return getattr(self._agent, "tool_memory", None)

    @property
    def skill_manager(self):
        return getattr(self._agent, "skill_manager", None)

    @property
    def tool_synthesizer(self):
        return getattr(self._agent, "tool_synthesizer", None)

    @property
    def unified_retriever(self):
        return getattr(self._agent, "unified_retriever", None)

    @property
    def crystallizer(self):
        return getattr(self._agent, "crystallizer", None)

    @property
    def crystallized_experience_manager(self):
        return self._crystallized_experience_manager

    @property
    def trace_manager(self):
        return getattr(self._agent, "trace_manager", None)

    @property
    def loop(self):
        return getattr(self._agent, "loop", None)

    @property
    def llm_client(self):
        return getattr(self._agent, "llm_client", None)

    @property
    def tool_executor(self):
        return getattr(self._agent, "tool_executor", None)

    @property
    def tool_execution_manager(self):
        """工具执行管理器（深度模块）"""
        return self._tool_execution_manager

    @property
    def memory_retrieval_chain(self):
        """记忆检索责任链（深度模块）"""
        return self._memory_retrieval_chain

    @property
    def post_chat_pipeline(self):
        return getattr(self._agent, "post_chat_pipeline", None)

    @property
    def idle_tracker(self):
        return getattr(self._agent, "idle_tracker", None)

    @property
    def session_manager(self):
        return getattr(self._agent, "session_manager", None)

    @property
    def _trajectory_recorder(self):
        return getattr(self._agent, "_trajectory_recorder", None)

    @property
    def session_sync_manager(self):
        """获取 SessionSyncManager（延迟导入）"""
        try:
            from neurova.sync.session_sync_manager import get_session_sync_manager

            return get_session_sync_manager()
        except Exception as e:
            logger.debug("SessionSyncManager 导入失败: %s", e)
            return None
