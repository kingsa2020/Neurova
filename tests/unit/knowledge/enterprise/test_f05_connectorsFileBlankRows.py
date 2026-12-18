# -*- coding: utf-8 -*-
"""知识 F-05：CSV/TSV 空行不得计入 offset 或产出空 dict，与 _countRows 口径一致。"""
from __future__ import annotations

import asyncio

import pytest

from neurova.knowledge.enterprise.connectors_file import FileRowAdapter
from neurova.knowledge.enterprise.protocols import SourceCursor


def _adapter(tmp_path, fmt="csv"):
    path = tmp_path / f"data.{fmt}"
    content = "a\tb\n1\t2\n\n3\t4\n" if fmt == "tsv" else "a,b\n1,2\n\n3,4\n"
    path.write_text(content, encoding="utf-8")
    return FileRowAdapter({"format": fmt, "path": str(path)}, "src_file")


def testCsvBlankRowSkippedAndPaginationConsistent(tmp_path):
    adapter = _adapter(tmp_path, "csv")

    batch1 = asyncio.run(adapter.fetchBatch(None, limit=1))
    assert batch1.rows == [{"a": "1", "b": "2"}]
    assert batch1.hasMore is True
    assert batch1.nextCursor is not None

    batch2 = asyncio.run(adapter.fetchBatch(SourceCursor(batch1.nextCursor.token), limit=1))
    assert batch2.rows == [{"a": "3", "b": "4"}], "空行占用了 offset 导致跳过有效行/产出空 dict"
    assert batch2.hasMore is False


def testCsvBatchLimitCountsOnlyEffectiveRows(tmp_path):
    adapter = _adapter(tmp_path, "csv")
    batch = asyncio.run(adapter.fetchBatch(None, limit=2))
    assert batch.rows == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
    assert batch.hasMore is False


def testTsvBlankRowSkipped(tmp_path):
    adapter = _adapter(tmp_path, "tsv")
    batch = asyncio.run(adapter.fetchBatch(None, limit=10))
    assert batch.rows == [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
