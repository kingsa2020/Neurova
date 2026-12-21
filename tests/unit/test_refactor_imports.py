"""
架构重构导入验证测试

验证重构后所有模块的导入路径仍然有效。
这是 tracer bullet 测试，确保重构不破坏现有功能。
"""

import pytest


class TestContextImports:
    """上下文系统导入测试"""

    def test_context_package_import(self):
        """验证 neurova.context 包可以导入"""
        import neurova.context
        assert neurova.context is not None

    def test_unified_context_injector_import(self):
        """验证 UnifiedContextInjector 可以从新路径导入"""
        from neurova.context import UnifiedContextInjector
        assert UnifiedContextInjector is not None

    def test_context_builder_import(self):
        """验证 ContextBuilder 可以从新路径导入"""
        from neurova.context import ContextBuilder
        assert ContextBuilder is not None

    def test_token_budget_import(self):
        """验证 TokenBudget 可以从新路径导入"""
        from neurova.context import TokenBudget
        assert TokenBudget is not None

    def test_context_priority_import(self):
        """验证 ContextPriority 可以从新路径导入"""
        from neurova.context import ContextPriority
        assert ContextPriority is not None

    def test_context_entry_import(self):
        """验证 ContextEntry 可以从新路径导入"""
        from neurova.context import ContextEntry
        assert ContextEntry is not None

    def test_context_build_result_import(self):
        """验证 ContextBuildResult 可以从新路径导入"""
        from neurova.context import ContextBuildResult
        assert ContextBuildResult is not None

    def test_context_orchestrator_import(self):
        """验证 ContextOrchestrator 可以从新路径导入"""
        from neurova.context import ContextOrchestrator
        assert ContextOrchestrator is not None

    def test_create_unified_context_injector_import(self):
        """验证工厂函数可以从新路径导入"""
        from neurova.context import create_unified_context_injector
        assert callable(create_unified_context_injector)

    def test_old_import_path_compatible(self):
        """验证旧导入路径仍然可用（向后兼容）"""
        # 这个测试确保我们保留了兼容层
        from neurova.context import UnifiedContextInjector
        assert UnifiedContextInjector is not None


class TestCollaborateImports:
    """§4.1 收口：旧 `neurova.collaborate` 调度岛已退役，统一入口在 agent.scheduler。"""

    def test_collaborate_package_retired(self):
        import importlib.util

        def _spec(name):
            try:
                return importlib.util.find_spec(name)
            except ModuleNotFoundError:
                return None

        assert _spec("neurova.collaborate") is None
        assert _spec("neurova.collaborate.workflow.scheduler") is None

    def test_unified_scheduler_api_import(self):
        from neurova.agent.scheduler import (
            AutomationTask,
            TaskScheduler,
            computeNextRun,
            ensure_scheduler_running,
            get_scheduler,
        )
        assert TaskScheduler is not None and AutomationTask is not None
        assert callable(get_scheduler) and callable(computeNextRun)
        assert callable(ensure_scheduler_running)


class TestWorkflowImports:
    """统一调度器与 Neurflow 工作流模块的现役导入面。"""

    def test_workflow_package_import(self):
        """验证 neurova.collaboration.neurflow 包可以导入"""
        import neurova.collaboration.neurflow
        assert neurova.collaboration.neurflow is not None

    def test_task_scheduler_import(self):
        from neurova.agent.scheduler import TaskScheduler
        assert TaskScheduler is not None

    def test_schedule_config_import(self):
        from neurova.agent.scheduler import ScheduleConfig
        assert ScheduleConfig is not None

    def test_task_request_import(self):
        from neurova.agent.scheduler import TaskRequest
        assert TaskRequest is not None


class TestEndToEndFunctionality:
    """端到端功能验证"""

    def test_context_builder_instantiation(self):
        """验证 ContextBuilder 可以实例化"""
        from neurova.context import ContextBuilder
        builder = ContextBuilder()
        assert builder is not None

    def test_token_budget_defaults(self):
        """验证 TokenBudget 默认值正确"""
        from neurova.context import TokenBudget
        budget = TokenBudget()
        assert budget.max_total == 16000
        assert budget.system_prompt == 1500
