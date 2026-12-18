# -*- coding: utf-8 -*-
"""F-10：零生产消费的 NeRF 位置编码器与 VolumeRenderer 死辅助面必须退役。"""
from __future__ import annotations

import importlib
import importlib.util


def testPositionalEncodingModuleIsRetired():
    assert importlib.util.find_spec(
        "neurova.cognitive_layers.memory_layer.positional_encoding"
    ) is None, "positional_encoding 仅测试/包导出消费，应退役"


def testMemoryLayerDoesNotReExportRetiredEncoders():
    memoryLayer = importlib.import_module("neurova.cognitive_layers.memory_layer")
    for retired in (
        "PositionalEncodingConfig",
        "PositionalEncoder",
        "TemporalPositionalEncoder",
        "EmotionPositionalEncoder",
        "ImportancePositionalEncoder",
        "create_temporal_encoder",
        "create_emotion_encoder",
        "create_importance_encoder",
        "create_volume_renderer",
        "get_volume_renderer",
    ):
        assert not hasattr(memoryLayer, retired), f"已退役导出 {retired} 不得回流"


def testVolumeRendererDropsDeadHelpersButKeepsLiveClass():
    volumeRenderer = importlib.import_module(
        "neurova.cognitive_layers.memory_layer.volume_renderer"
    )
    assert hasattr(volumeRenderer, "VolumeRenderer")
    assert hasattr(volumeRenderer, "ChannelSample")
    assert hasattr(volumeRenderer, "RenderedMemory")
    for retired in (
        "ChannelWeightStrategy",
        "create_volume_renderer",
        "get_volume_renderer",
    ):
        assert not hasattr(volumeRenderer, retired), f"零消费辅助面 {retired} 应删除"
