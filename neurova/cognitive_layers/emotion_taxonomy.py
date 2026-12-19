# -*- coding: utf-8 -*-
"""情感分类单一事实源（记忆分析器 / 情感中枢 / 持久化情绪共用）。

三套手抄分类（17/17/9）曾各带一份词表与枚举，同一文本在不同链路会落到不同
primary emotion 且无法互认。本模块收口：

- 枚举：`BasicEmotion`/`ComplexEmotion`/`AdvancedEmotion`/`SpecialEmotion` 17 细粒度
  标签 + `MEMORY_ANALYZER_LABELS`（记忆分析器 17 标签）+ 9 类持久化情绪；
- 词表与层次：`EMOTION_KEYWORDS` / `EMOTION_HIERARCHY` / `EMOTION_TAGS` 唯一一份；
- 跨体系映射：`PERSISTED_EMOTION_MAP` / `normalizePersistedEmotion` 把任意细粒度
  标签归一到 9 类持久化情绪，`aggregatePersistedScores` 供提示注入/API 聚合。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, Iterable, Mapping, Tuple


class BasicEmotion(str, Enum):
    """基本情感（原始情感）- 5 种"""

    JOY = "joy"
    SADNESS = "sadness"
    ANGER = "anger"
    FEAR = "fear"
    SURPRISE = "surprise"


class ComplexEmotion(str, Enum):
    """复合情感（派生情感）- 4 种"""

    DISGUST = "disgust"
    CONTEMPT = "contempt"
    ANTICIPATION = "anticipation"
    TRUST = "trust"


class AdvancedEmotion(str, Enum):
    """高级情感（社会性与道德性情感）- 4 种"""

    GUILT = "guilt"
    SHAME = "shame"
    PRIDE = "pride"
    EMBARRASSMENT = "embarrassment"


class SpecialEmotion(str, Enum):
    """特殊情感 - 4 种"""

    NOSTALGIA = "nostalgia"
    AWE = "awe"
    COMPASSION = "compassion"
    ENNUI = "ennui"


HUB_EMOTION_LABELS: Tuple[str, ...] = tuple(
    e.value for group in (BasicEmotion, ComplexEmotion, AdvancedEmotion, SpecialEmotion)
    for e in group
)

#: 9 类可持久化情绪（EmotionType 同源值；neutral 不进入 17 细粒度状态机）
PERSISTED_EMOTION_LABELS: Tuple[str, ...] = (
    "joy", "sadness", "anger", "fear", "surprise", "disgust", "trust",
    "anticipation", "neutral",
)

#: 记忆分析器（MemoryEmotionAnalyzer）原有的 17 标签集合
MEMORY_ANALYZER_LABELS: Tuple[str, ...] = (
    "joy", "sadness", "anger", "fear", "surprise", "disgust",
    "trust", "anticipation", "confusion", "frustration", "love", "gratitude",
    "nostalgia", "anxiety", "pride", "shame", "empathy",
)

#: 全量标签并集（17 中枢 + 记忆分析器扩展标签）
ALL_EMOTION_LABELS: Tuple[str, ...] = tuple(dict.fromkeys(
    HUB_EMOTION_LABELS + MEMORY_ANALYZER_LABELS
))

#: 任意细粒度标签 → 9 类持久化情绪。覆盖全部 ALL_EMOTION_LABELS，供语义分类器/
#: 提示注入/API/时间线口径统一；未收录标签回落 neutral。
PERSISTED_EMOTION_MAP: Dict[str, str] = {
    # 基础/复合/高级/特殊 17 类
    "joy": "joy",
    "sadness": "sadness",
    "anger": "anger",
    "fear": "fear",
    "surprise": "surprise",
    "disgust": "disgust",
    "contempt": "disgust",
    "anticipation": "anticipation",
    "trust": "trust",
    "guilt": "sadness",
    "shame": "sadness",
    "pride": "joy",
    "embarrassment": "sadness",
    "nostalgia": "sadness",
    "awe": "surprise",
    "compassion": "trust",
    "ennui": "sadness",
    # 记忆分析器扩展标签
    "confusion": "fear",
    "frustration": "anger",
    "love": "joy",
    "gratitude": "joy",
    "anxiety": "fear",
    "empathy": "trust",
    # 持久化中性
    "neutral": "neutral",
}

#: 四层分类元数据（记忆分析器旧表 + 中枢专属标签补齐）
EMOTION_HIERARCHY: Dict[str, Dict[str, Any]] = {
    "joy": {"layer": 1, "category": "positive", "intensity_range": (0.1, 1.0)},
    "sadness": {"layer": 1, "category": "negative", "intensity_range": (0.1, 1.0)},
    "anger": {"layer": 1, "category": "negative", "intensity_range": (0.1, 1.0)},
    "fear": {"layer": 1, "category": "negative", "intensity_range": (0.1, 1.0)},
    "surprise": {"layer": 1, "category": "neutral", "intensity_range": (0.1, 1.0)},
    "disgust": {"layer": 1, "category": "negative", "intensity_range": (0.1, 1.0)},
    "trust": {"layer": 2, "category": "positive", "intensity_range": (0.2, 0.8)},
    "anticipation": {"layer": 2, "category": "positive", "intensity_range": (0.2, 0.8)},
    "confusion": {"layer": 2, "category": "negative", "intensity_range": (0.2, 0.8)},
    "frustration": {"layer": 2, "category": "negative", "intensity_range": (0.2, 0.8)},
    "contempt": {"layer": 2, "category": "negative", "intensity_range": (0.2, 0.8)},
    "ennui": {"layer": 2, "category": "negative", "intensity_range": (0.2, 0.8)},
    "love": {"layer": 3, "category": "positive", "intensity_range": (0.3, 1.0)},
    "gratitude": {"layer": 3, "category": "positive", "intensity_range": (0.3, 0.9)},
    "nostalgia": {"layer": 3, "category": "mixed", "intensity_range": (0.3, 0.8)},
    "anxiety": {"layer": 3, "category": "negative", "intensity_range": (0.3, 0.9)},
    "guilt": {"layer": 3, "category": "negative", "intensity_range": (0.3, 0.9)},
    "embarrassment": {"layer": 3, "category": "negative", "intensity_range": (0.3, 0.9)},
    "awe": {"layer": 3, "category": "mixed", "intensity_range": (0.3, 0.9)},
    "pride": {"layer": 4, "category": "positive", "intensity_range": (0.4, 1.0)},
    "shame": {"layer": 4, "category": "negative", "intensity_range": (0.4, 1.0)},
    "empathy": {"layer": 4, "category": "positive", "intensity_range": (0.4, 0.9)},
    "compassion": {"layer": 4, "category": "positive", "intensity_range": (0.3, 0.9)},
}

#: 情感关键词映射（记忆分析器与中枢旧词表并集去重，唯一一份）
EMOTION_KEYWORDS: Dict[str, Tuple[str, ...]] = {
    "joy": (
        "happy", "joyful", "excited", "pleased", "delighted", "cheerful", "glad",
        "elated", "开心", "快乐", "高兴", "喜悦", "兴奋", "幸福", "愉快", "欣喜",
        "欢乐", "满足", "joy", "joyful",
    ),
    "sadness": (
        "sad", "unhappy", "depressed", "melancholy", "gloomy", "sorrowful",
        "悲伤", "难过", "伤心", "沮丧", "忧郁", "失落", "痛苦", "哀伤", "sorrow",
        "grief", "sad",
    ),
    "anger": (
        "angry", "furious", "rage", "irritated", "annoyed", "mad",
        "愤怒", "生气", "恼怒", "暴怒", "气愤", "恼火", "愤慨",
    ),
    "fear": (
        "afraid", "fearful", "scared", "terrified", "anxious", "worried", "nervous",
        "恐惧", "害怕", "担心", "焦虑", "紧张", "不安", "惊恐", "畏惧", "fear",
    ),
    "surprise": (
        "surprised", "astonished", "amazed", "shocked", "stunned",
        "惊讶", "震惊", "吃惊", "意外", "惊奇", "诧异",
    ),
    "disgust": (
        "disgusted", "repulsed", "revolted", "sickened", "nauseated",
        "厌恶", "恶心", "反感", "嫌弃", "讨厌",
    ),
    "trust": (
        "trust", "believe", "confide", "rely", "depend",
        "信任", "相信", "信赖", "依赖", "confidence",
    ),
    "anticipation": (
        "anticipate", "expect", "look forward", "await", "expectation",
        "期待", "盼望", "期望", "等待", "憧憬", "向往", "looking forward",
    ),
    "confusion": (
        "confused", "puzzled", "perplexed", "bewildered", "lost",
        "困惑", "迷惑", "迷茫", "不解",
    ),
    "frustration": (
        "frustrated", "disappointed", "discouraged", "let down",
        "挫折", "失望", "沮丧", "挫败",
    ),
    "love": (
        "love", "adore", "cherish", "affection", "fond",
        "爱", "热爱", "喜爱", "钟爱", "喜欢",
    ),
    "gratitude": (
        "grateful", "thankful", "appreciate", "obliged",
        "感激", "感谢", "感恩", "谢意",
    ),
    "nostalgia": (
        "nostalgic", "reminiscent", "sentimental", "reminisce", "miss", "longing",
        "怀旧", "怀念", "思念", "回忆",
    ),
    "anxiety": (
        "anxious", "worried", "uneasy", "apprehensive",
        "焦虑", "不安", "担忧", "忧虑",
    ),
    "pride": (
        "proud", "accomplished", "satisfied", "triumphant", "victorious", "pride",
        "自豪", "骄傲", "得意", "满足", "光荣",
    ),
    "shame": (
        "ashamed", "embarrassed", "humiliated", "mortified",
        "羞耻", "尴尬", "羞愧", "惭愧", "丢脸",
    ),
    "empathy": (
        "empathize", "understand", "compassion", "sympathize",
        "共情", "理解", "同情", "体谅",
    ),
    "contempt": (
        "contempt", "disdain", "scorn", "despise",
        "蔑视", "鄙视", "轻蔑", "看不起", "不屑",
    ),
    "guilt": (
        "guilt", "remorse", "regret", "contrite",
        "内疚", "愧疚", "自责", "悔恨",
    ),
    "embarrassment": (
        "embarrassed", "awkward", "self-conscious",
        "尴尬", "窘迫", "难为情", "不好意思",
    ),
    "awe": (
        "awe", "reverence", "wonder", "admiration",
        "敬畏", "崇敬", "惊叹",
    ),
    "compassion": (
        "compassion", "sympathy", "empathy", "pity",
        "同情", "怜悯", "慈悲", "心疼",
    ),
    "ennui": (
        "ennui", "boredom", "tedium", "weariness",
        "厌倦", "无聊", "烦闷", "倦怠",
    ),
}

#: 情感标签映射（17 中枢标签展示用，单源）
EMOTION_TAGS: Dict[str, Tuple[str, ...]] = {
    "joy": ("积极", "快乐", "愉悦"),
    "sadness": ("消极", "悲伤", "低落"),
    "anger": ("消极", "愤怒", "激动"),
    "fear": ("消极", "恐惧", "紧张"),
    "surprise": ("中性", "惊讶", "意外"),
    "disgust": ("消极", "厌恶", "反感"),
    "contempt": ("消极", "蔑视", "不屑"),
    "anticipation": ("积极", "期待", "盼望"),
    "trust": ("积极", "信任", "信赖"),
    "guilt": ("消极", "内疚", "自责"),
    "shame": ("消极", "羞耻", "羞愧"),
    "pride": ("积极", "自豪", "骄傲"),
    "embarrassment": ("消极", "尴尬", "窘迫"),
    "nostalgia": ("中性", "怀旧", "思念"),
    "awe": ("中性", "敬畏", "崇敬"),
    "compassion": ("积极", "同情", "怜悯"),
    "ennui": ("消极", "厌倦", "无聊"),
}


def emotionKeywordsFor(labels: Iterable[str]) -> Dict[str, list]:
    """取指定标签子集的词表副本（缺失标签跳过）。"""
    return {label: list(EMOTION_KEYWORDS[label]) for label in labels if label in EMOTION_KEYWORDS}


def emotionHierarchyFor(labels: Iterable[str]) -> Dict[str, Dict[str, Any]]:
    """取指定标签子集的四层元数据副本。"""
    return {label: dict(EMOTION_HIERARCHY[label]) for label in labels if label in EMOTION_HIERARCHY}


def normalizePersistedEmotion(label: Any, default: str = "neutral") -> str:
    """任意细粒度情感标签 → 9 类持久化情绪之一；未知值回落 default。"""
    raw = str(getattr(label, "value", label) or "").strip().lower()
    return PERSISTED_EMOTION_MAP.get(raw, default)


def aggregatePersistedScores(scores: Mapping[str, Any]) -> Dict[str, float]:
    """把细粒度分数聚合到 9 类持久化口径（提示注入/API/时间线共用）。"""
    merged: Dict[str, float] = {}
    for label, score in (scores or {}).items():
        try:
            value = float(score)
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        canonical = normalizePersistedEmotion(label)
        merged[canonical] = merged.get(canonical, 0.0) + value
    return merged
