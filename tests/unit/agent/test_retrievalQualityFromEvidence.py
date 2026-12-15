# -*- coding: utf-8 -*-
"""M1 质量契约：统一证据读数，`unevidenced` 不等同低分。

八生产方各自把证据（命中数/相关度/基座/跳数/常量）交给
`qualityFromEvidence`，只产出 `QualityReading`；旧适配器不再各持一套公式。
"""
from __future__ import annotations

import inspect

from neurova.agent.memory_retrieval_chain import (
    RetrievalQuality,
    RetrievalResult,
    meetsMinQuality,
    qualityRankKey,
    should_need_more_context,
)
from neurova.agent.retrieval_quality import (
    QualityReading,
    qualityFromEvidence,
)


def testWeightedEvidenceExposesScoreStateAndBasis():
    reading = qualityFromEvidence(
        source="unified",
        hits=5,
        relevance=0.5,
        weights={"count": 0.6, "relevance": 0.4},
    )

    assert isinstance(reading, QualityReading)
    assert reading.state == "measured"
    assert reading.score == 0.5
    assert reading.basis["source"] == "unified"
    assert reading.basis["hits"] == 5


def testNoHitsIsUnevidencedNotZeroConfidence():
    reading = qualityFromEvidence(source="empty", hits=0)

    assert reading.state == "unevidenced"
    assert reading.score == 0.0


def testConstantAndHopModesStaySingleSource():
    constant = qualityFromEvidence(source="cache", constant=0.4)
    hops = qualityFromEvidence(source="graph", hops=4)

    assert constant.score == 0.4
    assert hops.score == 0.55
    assert constant.basis["mode"] == "constant"
    assert hops.basis["mode"] == "hops"


def testRetrievalResultDefaultsMeasuredAndSerializesState():
    result = RetrievalResult(
        memories=[], source="legacy", quality=0.2,
        quality_level=RetrievalQuality.FAILED, retrieval_time=0.0,
    )

    assert result.quality_state == "measured"
    assert result.to_dict()["quality_state"] == "measured"


def testShouldNeedMoreContextTreatsUnevidencedAsUnknown():
    result = RetrievalResult(
        memories=[{"id": "m1"}], source="probe", quality=0.0,
        quality_level=RetrievalQuality.FAILED, retrieval_time=0.0,
        quality_state="unevidenced",
    )

    assert should_need_more_context(result) is True


def testChainGateAcceptsUnevidencedButNotEmpty():
    known = RetrievalResult(
        memories=[{"id": "m1"}], source="known", quality=0.0,
        quality_level=RetrievalQuality.FAILED, retrieval_time=0.0,
        quality_state="measured",
    )
    unknown = RetrievalResult(
        memories=[{"id": "m2"}], source="unknown", quality=0.0,
        quality_level=RetrievalQuality.FAILED, retrieval_time=0.0,
        quality_state="unevidenced",
    )
    empty = RetrievalResult(
        memories=[], source="empty", quality=0.0,
        quality_level=RetrievalQuality.FAILED, retrieval_time=0.0,
        quality_state="unevidenced",
    )

    assert meetsMinQuality(known, 0.3) is False
    assert meetsMinQuality(unknown, 0.3) is True, "unevidenced 不得按 0 分淘汰"
    assert meetsMinQuality(empty, 0.3) is False
    assert qualityRankKey(known) > qualityRankKey(unknown), "measured 读数应排在前面"


def testEightProducersDelegateToQualityFromEvidence():
    from neurova.agent import (
        annotation_retriever,
        graph_retriever_adapter,
        knowledge_retriever_adapter,
        retriever_adapters,
        tkg_retriever_adapter,
    )

    sources = [
        retriever_adapters.UnifiedRetrieverAdapter,
        retriever_adapters.MoERetrieverAdapter,
        retriever_adapters.CacheRetrieverAdapter,
        retriever_adapters.FallbackRetrieverAdapter,
        annotation_retriever.AnnotationRetrieverAdapter,
        graph_retriever_adapter.GraphRetrieverAdapter,
        knowledge_retriever_adapter.KnowledgeRetrieverAdapter,
        tkg_retriever_adapter.TKGRetrieverAdapter,
    ]
    for producer in sources:
        source = inspect.getsource(producer.get_quality_reading)
        assert "qualityFromEvidence" in source, \
            "%s 仍保留自有质量公式" % producer.__name__
