# -*- coding: utf-8 -*-
"""D0 文档漂移守卫：2026-06 的 MeMo 借名文档必须标注历史设计。

背景：这批文档把 arXiv:2605.15156 的 EM/MEM、反思 QA、结构化多轮协议，写成了
QueryEncoder/Retriever/FusionNetwork 的神经检索栈；其中 complete technical guide
还标着“生产就绪”。本守卫防止后续会话再把借名设计当论文机制。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEMORY_DOCS = ROOT / "docs" / "01-architecture" / "memory"

LEGACY_DOCS = (
    "memo-technical-overview.md",
    "memo-memory-model-design.md",
    "memo-query-encoder.md",
    "memo-memory-retriever.md",
    "memo-fusion-network.md",
    "memo-training-strategy.md",
    "auto-training-from-conversations.md",
    "integrated-memory-upgrade-with-training.md",
    "neRF-meMo-integration-analysis.md",
    "neurova-memory-system-complete-technical-guide.md",
)


def _readMemoryDoc(name: str) -> str:
    return (MEMORY_DOCS / name).read_text(encoding="utf-8")


def test_legacyMemoDocsAreMarkedAsHistoricalDesign():
    missing = [name for name in LEGACY_DOCS if "历史设计" not in _readMemoryDoc(name)]
    assert missing == [], f"缺少历史设计标记：{missing}"


def test_completeGuideIsNotProductionReady():
    text = _readMemoryDoc("neurova-memory-system-complete-technical-guide.md")
    assert "状态**: 生产就绪" not in text
    assert "历史设计（非现役架构" in text


def test_upgradePlanCarriesBorrowedNameNote():
    plan = ROOT / "docs" / "04-plans" / "memory-system-upgrade-plan-final.md"
    text = plan.read_text(encoding="utf-8")
    assert "借名说明" in text
    assert "不是同一机制" in text


def test_sleepStandingGateCommentMatchesCodeDefault():
    path = ROOT / "neurova" / "cognitive_layers" / "memory_layer" / "sleep.py"
    text = path.read_text(encoding="utf-8")
    assert "NEUROVA_STANDING_ANSWERS 默认 on" in text
