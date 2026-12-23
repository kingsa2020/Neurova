"""执行监控宿主单例（Core F-24 单一入口）。

- 执行监控：装配并对外提供 `ExecutionMonitor`；`/api/v1/monitor/*` 与
  `ToolExecutor`（`monitor_producer.recordToolExecution`）共用这一条入口。

旧 `shared_core/execution_engine.py` 外壳已退役：不再存在第二个宿主/单例。
"""

from __future__ import annotations

import threading
import typing

from neurova.core.logger import get_logger

logger = get_logger(__name__)

if typing.TYPE_CHECKING:
    from neurova.execution_engine.execution_monitor import ExecutionMonitor


class ExecutionEngine:
    """执行监控宿主单例（只装配 ExecutionMonitor）。"""

    _instance: typing.Optional["ExecutionEngine"] = None
    _lock = threading.RLock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._execution_monitor: typing.Optional["ExecutionMonitor"] = None
        self._init_components()
        self._initialized = True
        logger.info("ExecutionEngine 初始化完成")

    def _init_components(self) -> None:
        from neurova.execution_engine.execution_monitor import ExecutionMonitor

        self._execution_monitor = ExecutionMonitor()
        logger.debug("ExecutionEngine 组件初始化完成")

    def get_execution_monitor(self) -> typing.Optional["ExecutionMonitor"]:
        return self._execution_monitor


_execution_engine: typing.Optional[ExecutionEngine] = None
_execution_engine_lock = threading.Lock()


def get_execution_engine() -> ExecutionEngine:
    """获取执行监控宿主单例。"""
    global _execution_engine
    if _execution_engine is None:
        with _execution_engine_lock:
            if _execution_engine is None:
                _execution_engine = ExecutionEngine()
    return _execution_engine


def get_execution_monitor() -> typing.Optional["ExecutionMonitor"]:
    """获取进程级 ExecutionMonitor（端点与生产者统一入口）。"""
    return get_execution_engine().get_execution_monitor()


def reset_execution_engine() -> None:
    """重置宿主单例（测试隔离；两层清：模块缓存 + 类级 _instance）。"""
    global _execution_engine
    with _execution_engine_lock:
        _execution_engine = None
        ExecutionEngine._instance = None
    logger.debug("ExecutionEngine 单例已重置（模块缓存 + 类级 _instance）")
