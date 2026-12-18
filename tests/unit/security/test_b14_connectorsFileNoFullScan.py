# -*- coding: utf-8 -*-
"""B14（部分）：connectors_file 分页不再每批全文件计数，指纹按 stat 缓存。"""
from __future__ import annotations

import asyncio

from neurova.knowledge.enterprise import connectors_file as cf
from neurova.knowledge.enterprise.connectors_file import FileRowAdapter
from neurova.knowledge.enterprise.protocols import SourceCursor


def _make(tmp_path, rows=5, fmt="csv"):
    lines = ["a,b"] + [f"{i},v{i}" for i in range(rows)]
    path = tmp_path / f"data.{fmt}"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return FileRowAdapter({"format": fmt, "path": str(path)}, "src"), path


def testFetchBatchDoesNotFullCountRows(tmp_path, monkeypatch):
    adapter, _path = _make(tmp_path, rows=5)
    calls = []
    original = adapter._countRows

    def spy(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(adapter, "_countRows", spy)
    b1 = asyncio.run(adapter.fetchBatch(None, limit=2))
    assert [r["a"] for r in b1.rows] == ["0", "1"]
    assert b1.hasMore is True
    b2 = asyncio.run(adapter.fetchBatch(SourceCursor(b1.nextCursor.token), limit=2))
    assert [r["a"] for r in b2.rows] == ["2", "3"]
    assert b2.hasMore is True
    b3 = asyncio.run(adapter.fetchBatch(SourceCursor(b2.nextCursor.token), limit=2))
    assert [r["a"] for r in b3.rows] == ["4"]
    assert b3.hasMore is False
    assert calls == [], "分页路径仍在每批调用全文件计数 _countRows"


def testFingerprintCachedPerStatAndInvalidatedOnChange(tmp_path, monkeypatch):
    adapter, path = _make(tmp_path, rows=3)
    calls = []
    original = cf._fingerprint

    def spy(p):
        calls.append(str(p))
        return original(p)

    monkeypatch.setattr(cf, "_fingerprint", spy)
    b1 = asyncio.run(adapter.fetchBatch(None, limit=1))
    b2 = asyncio.run(adapter.fetchBatch(SourceCursor(b1.nextCursor.token), limit=1))
    assert len(calls) == 1, f"同文件连续分页重复全量哈希指纹：{len(calls)} 次"
    assert b2.rows == [{"a": "1", "b": "v1"}]

    path.write_text("a,b\n9,z9\n10,z10\n11,z11\n12,z12\n", encoding="utf-8")
    b3 = asyncio.run(adapter.fetchBatch(SourceCursor(b2.nextCursor.token), limit=2))
    assert b3.rows[0]["a"] == "9", "文件变更后游标未重置"
    assert len(calls) == 2, "文件 stat 变化后未重算指纹"
