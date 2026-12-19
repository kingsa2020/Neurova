# -*- coding: utf-8 -*-
"""B2：叙述层保存改为差异 upsert/delete，不再每次全表 DELETE+全量 INSERT。"""
from __future__ import annotations

from neurova.knowledge.foundation import narratives as narrMod
from neurova.knowledge.foundation.narratives import NarrativeStore


def testReplaceAllOnlyWritesChangedAndDeletedRows(tmp_path, monkeypatch):
    statements = []

    def trace(sql):
        statements.append(sql.strip())

    realConnect = narrMod.sqlite3.connect

    def tracedConnect(*args, **kwargs):
        conn = realConnect(*args, **kwargs)
        conn.set_trace_callback(trace)
        return conn

    monkeypatch.setattr(narrMod.sqlite3, "connect", tracedConnect)
    store = NarrativeStore(str(tmp_path / "facts.db"))
    items = {"a1": [
        {"knowledge_id": f"k{i}", "title": f"T{i}", "content": f"C{i}"}
        for i in range(100)
    ]}
    store.replaceAll(items)

    items["a1"][0]["title"] = "changed"
    items["a1"].pop()  # delete k99
    statements.clear()
    store.replaceAll(items)

    deletes = [s for s in statements if s.upper().startswith("DELETE FROM KNOWLEDGE_NARRATIVES")]
    inserts = [s for s in statements if s.upper().startswith("INSERT INTO KNOWLEDGE_NARRATIVES")]
    updates = [s for s in statements if s.upper().startswith("UPDATE KNOWLEDGE_NARRATIVES")]
    assert len(updates) == 1, f"应只 UPDATE 变更的一行，实际 {len(updates)}"
    assert len(deletes) == 1, f"应只 DELETE 被删的一行，实际 {len(deletes)}"
    assert len(inserts) == 0, f"未新增行不应 INSERT，实际 {len(inserts)}"

    loaded = store.loadAll()["a1"]
    assert len(loaded) == 99
    assert next(x for x in loaded if x["knowledge_id"] == "k0")["title"] == "changed"
