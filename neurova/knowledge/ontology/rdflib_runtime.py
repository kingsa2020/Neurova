# -*- coding: utf-8 -*-
"""rdflib 可用性唯一判定（§4.3）：rdf_import 与 sparql_query 共用同一探测。"""
from __future__ import annotations


def rdflibAvailable() -> bool:
    """rdflib 及其 SPARQL 插件均可导入才算可用（可选依赖 fail-soft）。"""
    try:
        import rdflib  # noqa: F401
        import rdflib.plugins.sparql  # noqa: F401
    except ImportError:
        return False
    return True
