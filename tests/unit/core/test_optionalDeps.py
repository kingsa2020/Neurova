# -*- coding: utf-8 -*-
"""可选依赖包（ASR/Browser 运行库）首启后台安装。

与模型权重同一纪律：非阻塞、每包一次（数据根标记）、失败隔离、可关闭
（NEUROVA_OPTIONAL_DEPS=0）。安装完成后必须重查 import，仍不可用则诚实失败。
"""

from __future__ import annotations

import pytest

from neurova.core import optional_deps


def test_installRunsPipGroupsAndMarksDone(tmp_path):
    calls = []
    state = {"ready": False}

    def fakePip(packages, index):
        calls.append((tuple(packages), index))
        state["ready"] = True

    def fakeCheck():
        return state["ready"]

    result = optional_deps.ensureOptionalBundle(
        "asr", pipRunner=fakePip, importCheck=fakeCheck, markerDir=tmp_path
    )
    assert result == "installed"
    assert calls, "应至少执行一组 pip 安装"
    assert (tmp_path / "asr.done").is_file()


def test_skipWhenImportsAlreadyAvailable(tmp_path):
    calls = []
    result = optional_deps.ensureOptionalBundle(
        "asr",
        pipRunner=lambda *a, **k: calls.append(a),
        importCheck=lambda: True,
        markerDir=tmp_path,
    )
    assert result == "skipped"
    assert calls == []
    assert not (tmp_path / "asr.done").exists()


def test_failureLeavesNoMarkerSoRetriesNextBoot(tmp_path):
    def failingPip(packages, index):
        raise RuntimeError("network down")

    result = optional_deps.ensureOptionalBundle(
        "asr", pipRunner=failingPip, importCheck=lambda: False, markerDir=tmp_path
    )
    assert result.startswith("failed")
    assert not (tmp_path / "asr.done").exists()


def test_installedButImportStillFailsIsHonestFailure(tmp_path):
    result = optional_deps.ensureOptionalBundle(
        "asr",
        pipRunner=lambda *a, **k: None,
        importCheck=lambda: False,
        markerDir=tmp_path,
    )
    assert result.startswith("failed")
    assert not (tmp_path / "asr.done").exists()


def test_envParsing(monkeypatch):
    monkeypatch.setenv(optional_deps.OPTIONAL_DEPS_ENV, "asr,browser")
    assert optional_deps.requestedBundles() == ["asr", "browser"]
    monkeypatch.setenv(optional_deps.OPTIONAL_DEPS_ENV, "0")
    assert optional_deps.requestedBundles() == []
    monkeypatch.delenv(optional_deps.OPTIONAL_DEPS_ENV, raising=False)
    assert optional_deps.requestedBundles() == ["asr"], "默认只装 ASR 运行库"
