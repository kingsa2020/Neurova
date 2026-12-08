# -*- coding: utf-8 -*-
"""embedding ONNX 权重的多源自动下载（国内优先 + 备份地址）。

背景：商店包不再内置 models/embedding 权重；官方 BAAI 仓库只有 safetensors
（需要 torch），ONNX 引擎必须用 Xenova 的 `onnx/model.onnx`。国内可达性排序：
ModelScope（Xenova 镜像，实测 4 秒）→ hf-mirror（备份）→ HF 直连 → 自定义直链。
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from neurova.tts import model_downloader as md


def _write(path: Path, size: int = 8):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


def test_modelScopeFirstThenFlatten(tmp_path, monkeypatch):
    calls = []

    def fakeMsSnapshot(repo_id, revision, allow_file_pattern, local_dir):
        calls.append(repo_id)
        _write(Path(local_dir) / "onnx" / "model.onnx")
        _write(Path(local_dir) / "tokenizer.json")
        _write(Path(local_dir) / "config.json")
        return str(local_dir)

    monkeypatch.setattr(md, "_msSnapshotDownload", fakeMsSnapshot, raising=False)
    dl = md.ModelDownloader(base_dir=str(tmp_path), verify_integrity=False)

    target = dl.ensure_onnx_embedding()

    assert calls == [md.MODEL_REGISTRY["bge-small-zh-v1.5"]["ms_onnx_repo_id"]]
    assert (Path(target) / "model.onnx").is_file(), "onnx/model.onnx 需拍平到模型根"
    assert dl.is_onnx_embedding_available()


def test_fallsBackToHfMirrorWhenModelScopeFails(tmp_path, monkeypatch):
    from neurova.tts import model_downloader as m

    def brokenMs(*a, **k):
        raise RuntimeError("modelscope down")

    hfCalls = []

    def fakeHfDownload(repo_id, filename, endpoint=None):
        hfCalls.append((filename, endpoint))
        dest = tmp_path / "hf-cache" / filename
        _write(dest)
        return str(dest)

    monkeypatch.setattr(m, "_msSnapshotDownload", brokenMs, raising=False)
    monkeypatch.setattr(m, "_hfHubDownload", fakeHfDownload, raising=False)
    dl = m.ModelDownloader(base_dir=str(tmp_path), verify_integrity=False)

    target = dl.ensure_onnx_embedding()

    assert hfCalls, "ModelScope 失败后必须尝试备份源"
    assert any(ep and "hf-mirror" in ep for _f, ep in hfCalls)
    assert (Path(target) / "model.onnx").is_file()


def test_customUrlBackupIsLastResort(tmp_path, monkeypatch):
    from neurova.tts import model_downloader as m

    def brokenMs(*a, **k):
        raise RuntimeError("ms down")

    def brokenHf(*a, **k):
        raise RuntimeError("hf down")

    fetched = []

    def fakeUrlretrieve(url, dest):
        fetched.append(url)
        _write(Path(dest))
        return (dest, None)

    monkeypatch.setattr(m, "_msSnapshotDownload", brokenMs, raising=False)
    monkeypatch.setattr(m, "_hfHubDownload", brokenHf, raising=False)
    monkeypatch.setattr(m, "_urlRetrieve", fakeUrlretrieve, raising=False)
    monkeypatch.setenv("NEUROVA_ONNX_EMBEDDING_URL", "https://example.com/model.onnx")
    monkeypatch.setenv("NEUROVA_ONNX_TOKENIZER_URL", "https://example.com/tokenizer.json")

    dl = m.ModelDownloader(base_dir=str(tmp_path), verify_integrity=False)
    target = dl.ensure_onnx_embedding()

    assert fetched == ["https://example.com/model.onnx", "https://example.com/tokenizer.json"]
    assert (Path(target) / "model.onnx").is_file()
    assert (Path(target) / "tokenizer.json").is_file()


def test_availableCheckRequiresBothFiles(tmp_path):
    dl = md.ModelDownloader(base_dir=str(tmp_path), verify_integrity=False)
    target = dl.get_model_dir("bge-small-zh-v1.5")
    _write(Path(target) / "model.onnx")
    assert not dl.is_onnx_embedding_available(), "缺 tokenizer 不能算就绪"
    _write(Path(target) / "tokenizer.json")
    assert dl.is_onnx_embedding_available()
