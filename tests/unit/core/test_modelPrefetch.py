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
