# -*- coding: utf-8 -*-
"""S7 硬退役守卫：旧链级 RRF 模块、开关与配对基线不得复活。"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def testLegacyRetrievalFusionModuleIsGone():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("neurova.agent.retrieval_fusion")


def testNoLegacyFusionReferencesInProduction():
    for relative in (
        "neurova/agent/memory_retrieval_chain.py",
        "neurova/mem_core.py",
        "neurova/knowledge/defaultOffFlags.py",
    ):
        text = (ROOT / relative).read_text(encoding="utf-8")
        assert "retrieval_fusion" not in text, relative
        assert "NEUROVA_RETRIEVAL_FUSION" not in text, relative


def testPairBaselineRetired():
    from neurova.agent.recall_coordinate import FusionWindow

    assert not hasattr(FusionWindow, "recordPair")
    assert "pairedCount" not in FusionWindow().readout()


def testD11RetiredFromDefaultOffRegistry():
    from neurova.knowledge.defaultOffFlags import DEFAULT_OFF_FLAGS

    assert all(flag.flagId != "D-11" for flag in DEFAULT_OFF_FLAGS)
