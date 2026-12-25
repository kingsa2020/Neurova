"""
Agent 包 — 统一入口

提供 Agent 核心类及其深度模块的统一导入路径。

使用方式:
    # 推荐方式（新路径）
    from neurova.agent import Agent, AgentConfig, MemCore

    # 或者导入子模块
    from neurova.agent.context_orchestrator import ContextOrchestrator
    from neurova.agent.tool_executor import ToolExecutor

    # 向后兼容（旧路径仍然可用）
    from neurova.agent_core import Agent, AgentConfig

模块结构:
    neurova.agent
    ├── Agent          # Agent 主类
    ├── AgentConfig    # Agent 配置
    ├── AgentLLMClient # Agent LLM 客户端
    ├── MemCore        # 记忆核心模块
    ├── ToolExecutor   # 工具执行模块
    ├── ChatPipeline   # 对话流程管线 (P5)
    └── loops/         # Agent Loop 系统

    ContextOrchestrator → neurova.context 包（统一路径）
"""

# 启动性能（2026-12-25）：门面不再急切导入整套对话/工具栈。
# 此前顶层 import chat_pipeline/loop_manager/tool_execution_manager/tool_executor/
# mem_core，任何 `from neurova.agent.turn_coordinator import ...`（chat/console 端点、
# agent_run_ledger 等启动期路径）都会连带把重栈导入一遍——路由注册阶段实测多耗
# 1~3.6s。改为 PEP 562 按需导入；公开面与对象恒等性不变。
_LAZY_EXPORT_MODULES = {
    "Agent": ("neurova.agent_core", "Agent"),
    "AgentConfig": ("neurova.agent_core", "AgentConfig"),
    "AgentLLMClient": ("neurova.agent_core", "AgentLLMClient"),
    "MemCore": ("neurova.mem_core", "MemCore"),
    "ToolExecutor": ("neurova.tool_executor", "ToolExecutor"),
    "ChatPipeline": ("neurova.agent.chat_pipeline", "ChatPipeline"),
    "ChatContext": ("neurova.agent.chat_pipeline", "ChatContext"),
    "LoopManager": ("neurova.agent.loop_manager", "LoopManager"),
    "LoopState": ("neurova.agent.loop_manager", "LoopState"),
    "LoopEvent": ("neurova.agent.loop_manager", "LoopEvent"),
    "ToolExecutionManager": ("neurova.agent.tool_execution_manager", "ToolExecutionManager"),
    "ToolExecutionContext": ("neurova.agent.tool_execution_manager", "ToolExecutionContext"),
    "TimeoutStrategy": ("neurova.agent.tool_execution_manager", "TimeoutStrategy"),
    "ExecutionStatus": ("neurova.agent.tool_execution_manager", "ExecutionStatus"),
    "ExecutionEvent": ("neurova.agent.tool_execution_manager", "ExecutionEvent"),
    "InitializationManager": ("neurova.agent.initialization_manager", "InitializationManager"),
    "create_initialization_manager": (
        "neurova.agent.initialization_manager", "create_initialization_manager",
    ),
    "get_initialization_manager": (
        "neurova.agent.initialization_manager", "get_initialization_manager",
    ),
    "reset_initialization_manager": (
        "neurova.agent.initialization_manager", "reset_initialization_manager",
    ),
    "register_loop": ("neurova.agent.loops.registry", "register_loop"),
    "find_agent_loop": ("neurova.agent.loops.registry", "find_agent_loop"),
}


def __getattr__(name: str):
    """按需导入公开名（PEP 562）；导入后缓存到模块字典，后续访问零额外开销。"""
    target = _LAZY_EXPORT_MODULES.get(name)
    if target is None:
        raise AttributeError(f"module 'neurova.agent' has no attribute {name!r}")
    module_path, attr = target
    import importlib

    value = getattr(importlib.import_module(module_path), attr)
    globals()[name] = value
    return value


__all__ = [
    # 核心类（延迟导入）
    "Agent",
    "AgentConfig",
    "AgentLLMClient",
    # 深度模块
    "MemCore",
    # ContextOrchestrator 已统一到 neurova.context 包
    "ToolExecutor",
    "ChatPipeline",
    "ChatContext",
    "LoopManager",
    "LoopState",
    "LoopEvent",
    "ToolExecutionManager",
    "ToolExecutionContext",
    "TimeoutStrategy",
    "ExecutionStatus",
    "ExecutionEvent",
    # 初始化管理
    "InitializationManager",
    "create_initialization_manager",
    "get_initialization_manager",
    "reset_initialization_manager",
    # Loop 系统
    "register_loop",
    "find_agent_loop",
]

# 版本信息
__version__ = "1.0.0"
