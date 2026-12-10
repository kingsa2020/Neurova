# -*- coding: utf-8 -*-
"""技能版本比较：X.Y.Z 严格 semver 走 ontology.semver 单一事实源，历史形状兼容。"""

from __future__ import annotations

from neurova.api.endpoints.skill_version_api import compare_versions


def testStrictSemverDelegatesToOntologySingleSource(monkeypatch):
    import neurova.knowledge.ontology.semver as semver_mod

    calls = []

    def fakeCompare(left, right):
        calls.append((left, right))
        return 0

    monkeypatch.setattr(semver_mod, "compareVersions", fakeCompare)
    assert compare_versions("1.2.3", "1.2.4") == 0
    assert calls == [("1.2.3", "1.2.4")], "严格 semver 必须委托 ontology.semver"


def testLegacyShapesKeepNumericFallback():
    # 非严格 X.Y.Z 仍走既有数字段比较（只读兼容；不在此笔改变历史口径）。
    assert compare_versions("1.2", "1.2.0") == -1
    assert compare_versions("1.2.3", "1.2") == 1
    assert compare_versions("1.10.0", "1.9.0") == 1
