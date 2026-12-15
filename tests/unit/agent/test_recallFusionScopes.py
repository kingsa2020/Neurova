# -*- coding: utf-8 -*-
"""S2 灰度：租户/agent 级 fusion mode 映射，未命中回全局。"""
from __future__ import annotations

import json

from neurova.agent.recall_coordinate import SCOPES_ENV, fusionMode


def testScopeMapOverridesGlobal(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    monkeypatch.setenv(SCOPES_ENV, json.dumps({
        "tenant-b": "off",
        "t1:a1": "shadow",
    }))

    assert fusionMode("tenant-b", "") == "off"
    assert fusionMode("t1", "a1") == "shadow"
    assert fusionMode("t2", "a2") == "on", "未命中回落全局"


def testInvalidScopeMapFallsBack(monkeypatch):
    monkeypatch.setenv("NEUROVA_RECALL_FUSION_V2", "on")
    monkeypatch.setenv(SCOPES_ENV, "{not-json")

    assert fusionMode("tenant-b", "a1") == "on"
