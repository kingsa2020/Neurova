# -*- coding: utf-8 -*-
"""首启模型预取（三个模型权重不随包，后台拉取）。

判据：每模型最多拉一次、已完成/已存在则跳过、单模型失败不影响其它模型、
ASR 在本机缺 whisper 运行库时诚实跳过而不是卡住启动。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from neurova.core import model_prefetch


class FakeDownloader:
    def __init__(self, fail: set | None = None):
        self.calls = []
        self.fail = fail or set()

    def is_model_available(self, name):
        return False

    def ensure_onnx_embedding(self):
        self.calls.append("embedding")
        if "embedding" in self.fail:
            raise RuntimeError("embedding failed")
        return Path("/tmp/emb")

    def ensure_model(self, name):
        self.calls.append(name)
        if name in self.fail:
            raise RuntimeError(f"{name} failed")
        return Path("/tmp") / name


def test_prefetchRunsEachModelOnceAndWritesMarkers(tmp_path):
    fake = FakeDownloader()
    first = model_prefetch.prefetchModels(
        downloader=fake, markerDir=tmp_path, include={"embedding", "tts", "asr"}
    )
    assert first["embedding"] == "downloaded"
    assert first["tts"] == "downloaded"
    assert (tmp_path / "embedding.done").is_file()
    assert (tmp_path / "tts.done").is_file()
    # embedding + moss-tts-nano 各一次
    assert fake.calls.count("embedding") == 1
    assert fake.calls.count("moss-tts-nano") == 1

    second = model_prefetch.prefetchModels(
        downloader=fake, markerDir=tmp_path, include={"embedding", "tts", "asr"}
    )
    assert second["embedding"] == "skipped"
    assert second["tts"] == "skipped"
    assert fake.calls.count("embedding") == 1, "标记存在时不得重复下载"


def test_prefetchIsolatesFailures(tmp_path):
    fake = FakeDownloader(fail={"embedding"})
    result = model_prefetch.prefetchModels(
        downloader=fake, markerDir=tmp_path, include={"embedding", "tts"}
    )
    assert result["embedding"].startswith("failed")
    assert result["tts"] == "downloaded"
    assert not (tmp_path / "embedding.done").exists()
    assert (tmp_path / "tts.done").exists()


def test_asrSkippedWhenWhisperMissing(tmp_path, monkeypatch):
    monkeypatch.setenv("NEUROVA_OPTIONAL_DEPS", "0")
    # 本机可能已有历史 ASR 权重；本用例只验证"运行库缺席"分支
    monkeypatch.setattr(model_prefetch, "_alreadyAvailable", lambda d, n: False)
    realFindSpec = importlib.util.find_spec

    def fakeFindSpec(name, *a, **k):
        if name == "whisper":
            return None
        return realFindSpec(name, *a, **k)

    monkeypatch.setattr(model_prefetch.importlib.util, "find_spec", fakeFindSpec)
    fake = FakeDownloader()
    result = model_prefetch.prefetchModels(
        downloader=fake, markerDir=tmp_path, include={"asr"}
    )
    assert result["asr"].startswith("skipped")
    assert fake.calls == []
    assert not (tmp_path / "asr.done").exists()


def test_asrInstallsRuntimeThenPrefetchesWeights(tmp_path, monkeypatch):
    """whisper 缺席时先走可选依赖安装；装好后继续拉 ASR 权重。"""
    monkeypatch.setenv("NEUROVA_OPTIONAL_DEPS", "asr")
    monkeypatch.setattr(model_prefetch, "_alreadyAvailable", lambda d, n: False)
    state = {"installed": False}
    from neurova.core import optional_deps as od
    from neurova.asr import model_downloader as asrMd

    def fakeEnsure(bundle):
        assert bundle == "asr"
        state["installed"] = True
        return "installed"

    monkeypatch.setattr(od, "ensureOptionalBundle", fakeEnsure)

    realFindSpec = importlib.util.find_spec

    def fakeFindSpec(name, *a, **k):
        if name == "whisper":
            return object() if state["installed"] else None
        return realFindSpec(name, *a, **k)

    monkeypatch.setattr(importlib.util, "find_spec", fakeFindSpec)
    calls = []
    monkeypatch.setattr(asrMd, "ensure_model", lambda size="base", device="cpu": calls.append(size))

    fake = FakeDownloader()
    result = model_prefetch.prefetchModels(
        downloader=fake, markerDir=tmp_path, include={"asr"}
    )
    assert result["asr"] == "downloaded"
    assert calls == ["base"], "运行库装好后才应拉权重，且只拉一次"
