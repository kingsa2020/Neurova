# -*- coding: utf-8 -*-
"""退役守卫：`neurova/media/config.py` 未接线第二套媒体配置实现已退役。

未接线事实：生产零 import，唯一消费方是 `test_runtime_landing_root.py` 的落点格；
`/api/v1/media/config` 与上传校验读写的是 `api/endpoints/media.py` 自持的
`_media_config`（数据根 `media_config.json`），与本模块的嵌套 `MediaStorageConfig`
并非同一模型，九项能力多数只有配置字段而无执行体。退役后端点 `_media_config`
是唯一事实源，本模块不得回树，也不得被生产或测试重新 import。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

from neurova.core import ast_scan

REPO = Path(__file__).resolve().parents[3]
OLD_PATH = REPO / "neurova" / "media" / "config.py"
OLD_DOTTED = "neurova.media.config"


class TestMediaConfigModuleRetired:
    def testOldFileIsGone(self):
        assert not OLD_PATH.is_file(), "media/config.py 未接线已退役，不得回树"

    def testOldModuleUnresolvable(self):
        try:
            spec = importlib.util.find_spec(OLD_DOTTED)
        except (ModuleNotFoundError, ValueError):
            spec = None
        assert spec is None, f"退役模块仍可解析：{OLD_DOTTED}"

    def testNoImportersAnywhere(self):
        production = ast_scan.importersOfModule(REPO / "neurova", OLD_DOTTED)
        tests = ast_scan.importersOfModule(REPO / "tests", OLD_DOTTED)
        assert production == [], f"生产仍在 import 退役媒体配置模块：{production}"
        assert tests == [], f"测试仍在 import 退役媒体配置模块：{tests}"

    def testProductionHasNoStaleReferences(self):
        offenders = []
        for path in (REPO / "neurova").rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            if "media/config.py" in text or "MediaStorageConfigManager" in text:
                offenders.append(path.relative_to(REPO).as_posix())
        assert offenders == [], f"生产源码仍引用已退役媒体配置：{offenders}"

    def testEndpointOwnsSingleConfigSource(self):
        endpoint = REPO / "neurova" / "api" / "endpoints" / "media.py"
        text = endpoint.read_text(encoding="utf-8")
        assert "_media_config" in text, "端点自持的媒体配置单源丢失"
        assert '@router.get("/config")' in text, "GET /media/config 端点丢失"
        assert '@router.put("/config")' in text, "PUT /media/config 端点丢失"

    def testPackageDocNoLongerAdvertisesRetiredManager(self):
        init = (REPO / "neurova" / "media" / "__init__.py").read_text(encoding="utf-8")
        assert "MediaStorageConfigManager" not in init, "media 包文档仍在宣传退役配置管理器"

    def testProtectedReverseGuardMarksRetired(self):
        face_guard = (
            REPO / "tests" / "unit" / "api" / "test_mediaManagerFaceRetired.py"
        ).read_text(encoding="utf-8")
        assert "需人裁" not in face_guard, "受保护反向断言仍把 media/config.py 标成需人裁"
        assert 'not (PKG / "media" / "config.py").is_file()' in face_guard, (
            "受保护反向断言须钉住 media/config.py 已退役"
        )
