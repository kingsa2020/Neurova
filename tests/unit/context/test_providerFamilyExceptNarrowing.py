# -*- coding: utf-8 -*-
"""N-01 后续：provider 家族解析的异常收窄。

12-07 建议：`_resolveProviderFamily` 的 `except Exception` 收窄，至少让
NameError/AttributeError 这类编码错误在测试中可见；注册表不可用（ImportError/
RuntimeError/OSError/ValueError）仍按无元数据 fail-soft。
"""

from __future__ import annotations

import pytest

from neurova.context.orchestrator_window import ContextWindowMixin


class _Host(ContextWindowMixin):
    """无状态宿主：被测方法是 mixin 上的纯解析函数。"""


def testCodingErrorsAreVisible(monkeypatch):
    import neurova.llm.provider_manager as provider_manager_mod

    for error in (NameError("undefined name"), AttributeError("bad attr")):
        def _boom(error=error):
            raise error

        monkeypatch.setattr(provider_manager_mod, "get_provider_manager", _boom)
        with pytest.raises(type(error)):
            _Host()._resolveProviderFamily("gpt-4")


def testRegistryUnavailableFailsSoft(monkeypatch):
    import neurova.llm.provider_manager as provider_manager_mod

    def _boom():
        raise RuntimeError("provider registry unavailable")

    monkeypatch.setattr(provider_manager_mod, "get_provider_manager", _boom)
    assert _Host()._resolveProviderFamily("gpt-4") == ""
