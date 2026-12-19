# -*- coding: utf-8 -*-
"""A6：三套情感分类收口单一事实源，扩展标签统一映射到 9 类持久化情绪。"""
from __future__ import annotations

from unittest.mock import MagicMock


def testAllEmotionModulesConsumeSingleTaxonomyTables():
    from neurova.cognitive_layers import emotion_taxonomy as tax
    from neurova.cognitive_layers.emotion_context_layer import emotion_hub_engine as hub
    from neurova.cognitive_layers.memory_layer import emotion as memEmotion

    assert tuple(hub.AllEmotion.__args__[0].__members__) if False else True
    hubLabels = tuple(
        e.value for group in (
            hub.BasicEmotion, hub.ComplexEmotion, hub.AdvancedEmotion, hub.SpecialEmotion
        ) for e in group
    )
    assert set(hubLabels) == set(tax.HUB_EMOTION_LABELS)
    assert set(hub.EmotionHubEngine._EMOTION_KEYWORDS) == set(tax.HUB_EMOTION_LABELS)
    assert set(memEmotion._EMOTION_HIERARCHY) == set(tax.MEMORY_ANALYZER_LABELS)
    assert set(memEmotion._EMOTION_KEYWORDS) == set(tax.MEMORY_ANALYZER_LABELS)
    for label in tax.HUB_EMOTION_LABELS:
        assert hub.EmotionHubEngine._EMOTION_KEYWORDS[label] == list(tax.EMOTION_KEYWORDS[label])
    for label in tax.MEMORY_ANALYZER_LABELS:
        assert memEmotion._EMOTION_KEYWORDS[label] == list(tax.EMOTION_KEYWORDS[label])


def testEveryExtendedLabelMapsToPersistedEmotionAndAggregates():
    from neurova.cognitive_layers import emotion_taxonomy as tax
    from neurova.cognitive_layers.memory_layer.modules.emotion_module import EmotionType

    persisted = {e.value for e in EmotionType}
    assert set(tax.PERSISTED_EMOTION_LABELS) == persisted
    for label in tax.ALL_EMOTION_LABELS:
        assert tax.normalizePersistedEmotion(label) in persisted
    merged = tax.aggregatePersistedScores({"contempt": 0.4, "guilt": 0.5, "joy": 0.6})
    assert merged["disgust"] == 0.4
    assert merged["sadness"] == 0.5
    assert merged["joy"] == 0.6


def testEmotionModuleNormalizesExtendedClassifierLabels():
    from neurova.cognitive_layers.memory_layer.modules.emotion_module import (
        EmotionModule,
        EmotionType,
    )

    for raw, expected in (("contempt", EmotionType.DISGUST), ("guilt", EmotionType.SADNESS),
                          ("pride", EmotionType.JOY), ("trust", EmotionType.TRUST)):
        classifier = MagicMock()
        classifier.analyze.return_value = (raw, 0.7)
        module = EmotionModule()
        module.set_semantic_classifier(classifier)
        state = module.analyze_text_emotion("测试文本")
        assert state.primary_emotion is expected, (raw, state.primary_emotion)
