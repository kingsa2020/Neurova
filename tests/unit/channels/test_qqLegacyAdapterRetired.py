# -*- coding: utf-8 -*-
"""旧 QQ 适配器退役守卫（审计 2026-12-03 D-01）。

生产渠道映射 `channel_type == "qq"` 已走 `channels/qq_ws.py`
（channel_config.py:1299-1305：旧 create_qq_adapter 只能发不能收）；
`channels/qq.py` 生产零导入，消费方只剩四个以它为主题的测试。
处置：模块与专测整体退役，其余测试里的 QQAdapter 参数/用例一并摘除。
"""

import importlib
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[3] / "neurova" / "channels" / "qq.py"


def testLegacyQQAdapterNotImportable():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.channels.qq")


def testLegacyQQAdapterFileRemoved():
    assert not MODULE.is_file(), "channels/qq.py 仍在仓里——生产零消费的旧适配器"
