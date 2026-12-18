# -*- coding: utf-8 -*-
"""API F-36 残余：_get_request_id 等同体 helper 收口 api.deps 单源。"""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace


def testDepsExposesCanonicalRequestId():
    from neurova.api.deps import get_request_id

    req = SimpleNamespace(state=SimpleNamespace(request_id="req-1"))
    assert get_request_id(req) == "req-1"
    assert get_request_id(SimpleNamespace(state=SimpleNamespace()), default="unknown") == "unknown"
    assert get_request_id(None, default=None) is None
    assert get_request_id(SimpleNamespace(state=SimpleNamespace()), default="") == ""
    fresh = get_request_id(SimpleNamespace(state=SimpleNamespace()))
    assert isinstance(fresh, str) and len(fresh) >= 32


def testNoLocalRequestIdHelperDefinitionsRemain():
    root = Path(__file__).resolve().parents[3] / "neurova" / "api"
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"^def _get_request_id\(", text, re.M):
            offenders.append(str(path.relative_to(root)))
    assert offenders == [], f"_get_request_id 重复定义残留：{offenders}"


def testModuleHelpersKeepFallbackSemantics():
    from neurova.api.endpoints import chat, knowledge_graph_api, memory_enhancement, shared_config
    from neurova.api.endpoints.memory import base as memoryBase

    req = SimpleNamespace(state=SimpleNamespace(request_id="req-x"))
    empty = SimpleNamespace(state=SimpleNamespace())
    assert chat._get_request_id(req) == "req-x"
    assert isinstance(chat._get_request_id(empty), str)
    assert knowledge_graph_api._get_request_id(empty) == "unknown"
    assert shared_config._get_request_id(empty) == "unknown"
    assert memory_enhancement._get_request_id(empty) == ""
    assert memoryBase._get_request_id(req) == "req-x"
    assert memoryBase._get_request_id(empty) is None
    assert memoryBase._get_request_id(None) is None
