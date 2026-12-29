# -*- coding: utf-8 -*-
"""R02：Agent 迁移导入错误提示折叠 403/413 同效分支，保留 409 冲突提示。"""
from __future__ import annotations

from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
PAGE = REPO_ROOT / "NeurUI/src/pages/AgentListPage.vue"


def _migrationImportHandler() -> str:
    source = PAGE.read_text(encoding="utf-8")
    start = source.index("const handleMigrationImport = async")
    end = source.index("const viewOptions = computed", start)
    return source[start:end]


def testMigrationImportErrorBranchesFolded():
    handler = _migrationImportHandler()

    assert "status === 403" not in handler, "403 分支与默认失败提示完全相同，应折叠"
    assert "status === 413" not in handler, "413 分支与默认失败提示完全相同，应折叠"
    assert "status === 409" in handler, "409 冲突提示必须保留独立语义"
    fallback = "message.error(detail || t('agent.migrationImportFailed'))"
    assert handler.count(fallback) == 1, (
        f"通用失败提示应只保留一处，实际 {handler.count(fallback)} 处"
    )
