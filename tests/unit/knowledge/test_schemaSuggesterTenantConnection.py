# -*- coding: utf-8 -*-
"""SchemaSuggester 全部 SQL 面走 TenantConnection（Batch 3 余量）。"""

from __future__ import annotations

import hashlib
import inspect
import json

from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
from neurova.knowledge.ontology.schema_suggester import SchemaSuggester


def test_schemaSuggesterSqlSitesUseTenantConnection():
    for fn in (
        SchemaSuggester.listSuggestions,
        SchemaSuggester.decideSuggestion,
        SchemaSuggester._hasActiveSuggestion,
        SchemaSuggester._recordSuggestion,
    ):
        source = inspect.getsource(fn)
        assert "TenantConnection" in source, fn.__name__
        assert "tenant_sql_where" not in source, fn.__name__
        assert "self._store._conn.execute" not in source, fn.__name__
    listSource = inspect.getsource(SchemaSuggester.listSuggestions)
    assert "tenantSqlPredicate" in listSource
    decideSource = inspect.getsource(SchemaSuggester.decideSuggestion)
    assert "TenantQueryBuilder" in decideSource
    recordSource = inspect.getsource(SchemaSuggester._recordSuggestion)
    assert "TenantQueryBuilder" in recordSource


def test_schemaSuggesterSuggestionsAreTenantScoped():
    store = KnowledgeFactStore(":memory:")
    try:
        suggester = SchemaSuggester(store)
        idT1 = suggester._recordSuggestion(
            "t1", "src", "term", "tbl_one", {"name": "One"}, "rule", 0.5
        )
        idT2 = suggester._recordSuggestion(
            "t2", "src", "term", "tbl_two", {"name": "Two"}, "rule", 0.5
        )
        assert [r["suggestion_id"] for r in suggester.listSuggestions("t1")] == [idT1]
        assert suggester._hasActiveSuggestion("t1", "src", "term", "tbl_one") is True
        assert suggester._hasActiveSuggestion("t1", "src", "term", "tbl_two") is False
        try:
            suggester.decideSuggestion("t2", idT1, "rejected", reviewedBy="u1")
            raise AssertionError("跨租户审批建议必须被拒")
        except LookupError:
            pass
        evidenceHash = hashlib.sha256(
            json.dumps({"name": "One"}, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        result = suggester.decideSuggestion(
            "t1", idT1, "rejected", reviewedBy="u1", evidenceHash=evidenceHash
        )
        assert result["status"] == "rejected"
        assert [r["suggestion_id"] for r in suggester.listSuggestions("t2")] == [idT2]
    finally:
        store.close()