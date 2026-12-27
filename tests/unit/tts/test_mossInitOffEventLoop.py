# -*- coding: utf-8 -*-
"""MOSSNanTTS.initialize 的同步重活必须离事件循环。

TTS 懒释放（lazy_release）后重请求时，`TTSManager._preheat_heavy` 后台预热
协程会调 `MOSSNanTTS.initialize()`（加载 ONNX 图 + sentencepiece + 探测推理，
实测 5-16s）。它此前是 async 方法内的同步体，直接冻住事件循环（/health 超时），
并把本轮 SSE 的 done 拖后十余秒。
"""

import asyncio
import sys
import threading
import time
import types

import pytest

from neurova.tts import moss_nano
from neurova.tts.moss_nano import MOSSNanTTS


class _FakeOrt:
    class SessionOptions:
        graph_optimization_level = None
        inter_op_num_threads = 0
        intra_op_num_threads = 0

    class GraphOptimizationLevel:
        ORT_ENABLE_ALL = 1

    @staticmethod
    def InferenceSession(path, sess_options=None):
        return object()


@pytest.fixture()
def fake_moss(tmp_path, monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        types.SimpleNamespace(
            SessionOptions=_FakeOrt.SessionOptions,
            GraphOptimizationLevel=_FakeOrt.GraphOptimizationLevel,
            InferenceSession=_FakeOrt.InferenceSession,
        ),
    )
    model_dir = tmp_path / "moss"
    model_dir.mkdir()
    for fname in (
        "moss_tts_prefill.onnx",
        "moss_tts_decode_step.onnx",
        "moss_tts_local_fixed_sampled_frame.onnx",
        "moss_audio_tokenizer_decode_full.onnx",
    ):
        (model_dir / fname).write_bytes(b"x")
    downloader = types.SimpleNamespace(
        is_model_available=lambda name: True,
        get_model_dir=lambda name: model_dir,
        ensure_model=lambda name: model_dir,
    )
    monkeypatch.setattr(moss_nano, "get_model_downloader", lambda: downloader)
    engine = MOSSNanTTS(
        model_dir=str(model_dir), tokenizer_dir=str(model_dir), auto_download=False
    )
    engine._load_manifest = lambda: {"builtin_voices": {}}
    engine._load_sentencepiece = lambda: None
    probeThreads = []

    def _probe():
        probeThreads.append(threading.get_ident())
        time.sleep(0.4)
        return True

    engine._probe_inference_capability = _probe
    return engine, probeThreads


@pytest.mark.asyncio
async def test_initialize_runsProbeOffEventLoop(fake_moss):
    engine, probeThreads = fake_moss
    loopThread = threading.get_ident()
    ticks = 0

    async def _ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.02)

    ticker = asyncio.create_task(_ticker())
    await asyncio.sleep(0)
    try:
        assert await engine.initialize() is True
    finally:
        ticker.cancel()
        try:
            await ticker
        except asyncio.CancelledError:
            pass

    assert probeThreads, "能力自检未被调用"
    assert probeThreads[0] != loopThread, (
        "MOSSNanTTS.initialize 仍在事件循环线程同步执行（会冻住事件循环）"
    )
    assert ticks >= 5, f"事件循环在 TTS 初始化期间被阻塞（ticks={ticks}）"
