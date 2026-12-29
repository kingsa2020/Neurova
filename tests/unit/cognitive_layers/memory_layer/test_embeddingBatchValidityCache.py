# -*- coding: utf-8 -*-
"""M04：批量编码逐项有效性判断与缓存防投毒守卫。

失败（全零）向量不得写入模型缓存；混合批只重试失败项并保留正常向量；
恢复后重试必须拿到真实向量；旧缓存中的零值必须视为未命中并被覆盖。
"""
from __future__ import annotations

import base64
import hashlib
import json
from array import array

import pytest

from neurova.cognitive_layers.memory_layer import unified_vector_store as uvs
from neurova.cognitive_layers.memory_layer.unified_vector_store import UnifiedVectorStore


@pytest.fixture
def cache_env(tmp_path, monkeypatch):
    path = tmp_path / "embedding_cache.json"
    monkeypatch.setenv("NEUROVA_EMBEDDING_CACHE", str(path))
    uvs.reset_embedding_cache()
    yield path
    uvs.reset_embedding_cache()


def _cacheKey(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RecoveringEncoder:
    """第一次批量与逐条都返回零/None，随后恢复为真实向量。"""

    def __init__(self, model_name="recover-model"):
        self.model_name = model_name
        self.is_initialized = True
        self._dim = 2
        self.batch_calls = []
        self.encode_calls = []
        self.encode_or_none_calls = []

    def encode(self, text):
        self.encode_calls.append(text)
        return [0.0, 0.0]

    def encode_batch(self, texts):
        self.batch_calls.append(list(texts))
        if len(self.batch_calls) == 1:
            return [[0.0, 0.0] for _ in texts]
        return [[1.0, 0.0] for _ in texts]

    def encodeOrNone(self, text):
        self.encode_or_none_calls.append(text)
        if len(self.encode_or_none_calls) == 1:
            return None
        return [1.0, 0.0]


class MixedEncoder:
    """同一批中正常文本给真向量，失败文本给零向量/None。"""

    def __init__(self, model_name="mixed-model"):
        self.model_name = model_name
        self.is_initialized = True
        self._dim = 2
        self.batch_calls = []
        self.encode_calls = []
        self.encode_or_none_calls = []

    def encode(self, text):
        self.encode_calls.append(text)
        return [1.0, 0.0] if text == "正常文本" else [0.0, 0.0]

    def encode_batch(self, texts):
        self.batch_calls.append(list(texts))
        return [
            [1.0, 0.0] if text == "正常文本" else [0.0, 0.0]
            for text in texts
        ]

    def encodeOrNone(self, text):
        self.encode_or_none_calls.append(text)
        return [1.0, 0.0] if text == "正常文本" else None


class NoOrNoneEncoder(MixedEncoder):
    """没有 encodeOrNone 的编码器：仍须用统一零向量判据拦截失败项。"""

    encodeOrNone = None


class HealthyEncoder:
    def __init__(self, model_name="recover-model"):
        self.model_name = model_name
        self.is_initialized = True
        self._dim = 2
        self.batch_calls = []

    def encode(self, text):
        return [1.0, 0.0]

    def encode_batch(self, texts):
        self.batch_calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    def encodeOrNone(self, text):
        return [1.0, 0.0]


def testFailedBatchFallsBackWithoutPollutingModelCacheAndRecovers(cache_env):
    store = UnifiedVectorStore(backend="onnx")
    encoder = RecoveringEncoder()
    store._encoder = encoder

    first = store.encode_batch(["重复文本"])[0]
    assert len(first) == 100, "降级向量应为 TF-IDF 维度（空词表定维 100）"
    assert any(first), "失败项不得返回全零占位"
    assert encoder.batch_calls == [["重复文本"]]
    assert encoder.encode_calls == [], "逐条重试不得走 encode，应走 encodeOrNone"
    assert encoder.encode_or_none_calls == ["重复文本"]
    entries = store._cacheEntries()
    assert entries is not None
    assert _cacheKey("重复文本") not in entries, "失败项不得写入模型缓存"

    second = store.encode_batch(["重复文本", "新文本"])
    assert second == [[1.0, 0.0], [1.0, 0.0]], "恢复后同文本与新文本都应拿到真向量"
    assert len(encoder.batch_calls) == 2
    entries = store._cacheEntries()
    assert _cacheKey("重复文本") in entries
    assert _cacheKey("新文本") in entries
    assert store._cacheGet(entries, "重复文本") == pytest.approx([1.0, 0.0], rel=1e-5)

    third = store.encode_batch(["重复文本"])
    assert third[0] == pytest.approx([1.0, 0.0], rel=1e-5)
    assert len(encoder.batch_calls) == 2, "有效向量应已入缓存，第三轮不再重编码"


def testMixedBatchKeepsValidCachesOnlyValidAndRetriesOnlyFailed(cache_env):
    store = UnifiedVectorStore(backend="onnx")
    encoder = MixedEncoder()
    store._encoder = encoder

    result = store.encode_batch(["正常文本", "失败文本"])
    assert result[0] == pytest.approx([1.0, 0.0], rel=1e-5)
    assert len(result[1]) == 100 and any(result[1]), "失败项应退回非零 TF-IDF 向量"
    assert encoder.batch_calls == [["正常文本", "失败文本"]]
    assert encoder.encode_or_none_calls == ["失败文本"], "只应逐条重试失败项"
    assert encoder.encode_calls == []

    entries = store._cacheEntries()
    assert _cacheKey("正常文本") in entries
    assert _cacheKey("失败文本") not in entries


def testNoOrNoneEncoderStillGuardsZeroVectors(cache_env):
    store = UnifiedVectorStore(backend="onnx")
    encoder = NoOrNoneEncoder()
    store._encoder = encoder

    result = store.encode_batch(["正常文本", "失败文本"])
    assert result[0] == pytest.approx([1.0, 0.0], rel=1e-5)
    assert len(result[1]) == 100 and any(result[1])
    entries = store._cacheEntries()
    assert _cacheKey("正常文本") in entries
    assert _cacheKey("失败文本") not in entries


def testLegacyZeroCacheEntryIsIgnoredAndReplaced(cache_env):
    legacy_zero = base64.b64encode(array("f", [0.0, 0.0]).tobytes()).decode("ascii")
    cache_env.write_text(
        json.dumps(
            {
                "namespaces": {
                    "onnx:recover-model": {_cacheKey("旧零文本"): legacy_zero}
                }
            }
        ),
        encoding="utf-8",
    )
    uvs.reset_embedding_cache()

    store = UnifiedVectorStore(backend="onnx")
    encoder = HealthyEncoder()
    store._encoder = encoder

    result = store.encode_batch(["旧零文本"])[0]
    assert result == pytest.approx([1.0, 0.0], rel=1e-5), (
        "旧零值缓存必须视为未命中并重新编码，不能直接复用"
    )
    assert encoder.batch_calls == [["旧零文本"]]
    entries = store._cacheEntries()
    assert store._cacheGet(entries, "旧零文本") == pytest.approx([1.0, 0.0], rel=1e-5)
    uvs.flush_embedding_cache()
    persisted = json.loads(cache_env.read_text(encoding="utf-8"))
    assert persisted["namespaces"]["onnx:recover-model"][_cacheKey("旧零文本")] != legacy_zero
