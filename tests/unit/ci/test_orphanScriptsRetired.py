# -*- coding: utf-8 -*-
"""P3-3 守卫：无生产/CI 引用的孤儿脚本退役后不得回流。

五个脚本（console_api_coverage_script / api_async_script / api_direct_script /
api_quick_script / auth_direct_script）均为旧 console 覆盖/调试脚本，全仓仅历史
文档清单提及；其中四份含旧默认口令字面量已随 P0-1 删除，剩余一份为过时的
未认证 `/console/*` 测试脚本，与现行 `/api/v1/console` 契约和既有 tests/test_api
套件重复，按死码退役。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
RETIRED_SCRIPTS = (
    "scripts/console_api_coverage_script.py",
    "scripts/api_async_script.py",
    "scripts/api_direct_script.py",
    "scripts/api_quick_script.py",
    "scripts/auth_direct_script.py",
)


def testRetiredOrphanScriptsStayDeleted():
    stillPresent = [rel for rel in RETIRED_SCRIPTS if (ROOT / rel).exists()]
    assert stillPresent == [], f"已退役的孤儿脚本被复活：{stillPresent}"
