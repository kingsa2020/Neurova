# -*- coding: utf-8 -*-
"""C13：已有模型加载前完整性校验（size/mtime 缓存）与 ASR/ONNX 权重清单。"""
from __future__ import annotations

import hashlib
import sys

import pytest

from neurova.tts import model_integrity as mi
from neurova.tts import model_downloader as md
from neurova.tts.model_downloader import MODEL_REGISTRY


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def testExistingTamperedModelRefusedAndVerificationCached(tmp_path, monkeypatch):
    model = "moss-tts-nano"
    base = tmp_path / "models"
    model_dir = base / MODEL_REGISTRY[model]["local_dir"]
    model_dir.mkdir(parents=True)
    for name in MODEL_REGISTRY[model]["required_files"]:
        (model_dir / name).write_bytes(b"good" if name == "moss_tts_prefill.onnx" else b"x")
    monkeypatch.setitem(mi.MANIFEST, model, {"moss_tts_prefill.onnx": _digest(b"good")})

    hash_calls = []
    real_hash = mi.sha256_file

    def counting_hash(path):
        hash_calls.append(str(path))
        return real_hash(path)

    monkeypatch.setattr(mi, "sha256_file", counting_hash)
    dl = md.ModelDownloader(base_dir=str(base), verify_integrity=True)
    assert dl.ensure_model(model, source="modelscope") == model_dir
    assert len(hash_calls) == 1

    # 同 size/mtime：命中缓存，不重复读盘算哈希
    assert dl.ensure_model(model, source="modelscope") == model_dir
    assert len(hash_calls) == 1

    # 已存在但被篡改：必须拒绝加载，且不得以“已存在”短路
    (model_dir / "moss_tts_prefill.onnx").write_bytes(b"evil-tampered")
    with pytest.raises(RuntimeError, match="完整性校验失败"):
        dl.ensure_model(model, source="modelscope")


def testOnnxEmbeddingExistingModelVerifiedBeforeReuse(tmp_path, monkeypatch):
    target = tmp_path / "bge"
    target.mkdir()
    (target / "model.onnx").write_bytes(b"good-onnx")
    (target / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(mi.MANIFEST, "bge-small-zh-v1.5", {
        "model.onnx": _digest(b"good-onnx"),
    })
    dl = md.ModelDownloader(base_dir=str(tmp_path / "base"), verify_integrity=True)
    monkeypatch.setattr(dl, "get_model_dir", lambda name: target)
    assert dl.ensure_onnx_embedding() == target

    (target / "model.onnx").write_bytes(b"tampered-onnx")
    with pytest.raises(RuntimeError, match="完整性校验失败"):
        dl.ensure_onnx_embedding()


def testAsrWeightsHaveManifestAndTamperedFileNotLoaded(tmp_path, monkeypatch):
    from neurova.asr import model_downloader as asr

    assert mi.manifest_for("whisper-base").get("base.pt") == (
        "ed3a0b6b1c0edf879ad9b11b1af5a0e6ab5db9205f891f668f8b0e6c6326e34e"
    )
    assert mi.manifest_for("whisper-small").get("small.pt")
    assert mi.manifest_for("whisper-tiny").get("tiny.pt")

    monkeypatch.setattr(asr, "get_asr_model_dir", lambda: tmp_path)
    (tmp_path / "base.pt").write_bytes(b"tampered-whisper")
    monkeypatch.setitem(mi.MANIFEST, "whisper-base", {"base.pt": _digest(b"clean")})

    called = []

    class FakeWhisper:
        @staticmethod
        def load_model(*args, **kwargs):
            called.append(True)
            raise AssertionError("损坏权重不得进入 whisper.load_model")

    monkeypatch.setitem(sys.modules, "whisper", FakeWhisper)
    assert asr.ensure_model("base", device="cpu") is None
    assert called == []
