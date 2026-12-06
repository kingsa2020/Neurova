# -*- coding: utf-8 -*-
"""Module._log 的日志级别契约（审计 2026-12-03 P2-01）。

根因：仓内曾有两份 LogLevel（core/logger.py 字符串 Enum 与
core/log_level.py IntEnum）。Module._log 用 getattr(logger, level) 取
方法名，只接受字符串；LLMProviderManager 传的恰是 IntEnum，getattr 抛
``TypeError: attribute name must be string``，又被 Module.initialize 吞成
ModuleState.ERROR + False。

收口方向：保留 core/logger.py 的字符串 Enum（LogManager 的 by_level 键、
API 展示与 base_plugin 都按字符串消费），删除 IntEnum 第二份定义。
本文件钉住收口后的契约：

1. Module._log 接受 logger.LogLevel 枚举（归一为方法名），不再抛 TypeError；
2. LLMProviderManager.initialize()/start()/stop() 在真实生命周期上返回 True。
"""

from neurova.core.logger import LogLevel
from neurova.core.module_system import Module, ModuleState


class _ProbeModule(Module):
    """最小 Module 子类：只为打一行日志。"""


class _CapturingLogger:
    def __init__(self) -> None:
        self.records = []

    def info(self, message, **kwargs) -> None:
        self.records.append(("info", message))


def test_moduleLogAcceptsLoggerLevelEnum():
    module = _ProbeModule()
    module._logger = _CapturingLogger()
    module._log(LogLevel.INFO, "probe")
    assert module._logger.records == [("info", "[_ProbeModule] probe")]


def test_providerManagerLifecycleSucceeds(tmp_path):
    from neurova.llm.provider_manager import LLMProviderManager

    manager = LLMProviderManager({"config_path": str(tmp_path / "providers.json")})
    assert manager.initialize() is True
    assert manager.state != ModuleState.ERROR
    assert manager.start() is True
    assert manager.state != ModuleState.ERROR
    assert manager.stop() is True
