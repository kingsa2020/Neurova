"""
MemorySettingsConfig — 记忆系统统一配置中心

所有可调参数的单一事实源。模块通过 get_memory_settings().get("section.param") 读取。
配置持久化到 JSON 文件，API 通过 update/save/reset 操作。
"""

import json
from neurova.core.logger import get_logger
import os
import threading
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from neurova.core.data_root import callerPath

logger = get_logger(__name__)

# HS-19（R7/R8 退役）：以下配置键历史上只写不读（无任何运行时消费方），
# 保留在 schema 里会让配置页"保存成功但行为不变"。现显式登记为退役键：
# schema/读面不再产出、读取与写入均抛 DeprecatedSettingError、API 显式报错。
DEPRECATED_SETTING_KEYS: Tuple[str, ...] = (
    "auto_context.update_interval",
    "auto_context.compression_threshold_days",
    "auto_context.temperature_decay_rate",
    "activation.decay_rate",
    "activation.weight_context",
    "activation.weight_semantic",
    "activation.weight_emotional",
    "activation.weight_temporal",
    "activation.weight_frequency",
    "activation.weight_spread",
    "graph.time_decay",
    "vector_search.max_features",
    "vector_search.min_df",
    "vector_search.max_df",
)

#: 整组退役的分组（GET /settings/{section} 显式 410，而非"未知分组 404"）
DEPRECATED_SETTING_SECTIONS: Tuple[str, ...] = ("auto_context", "activation")

_DEPRECATED_KEY_SET = frozenset(DEPRECATED_SETTING_KEYS)
_DEPRECATED_SECTION_SET = frozenset(DEPRECATED_SETTING_SECTIONS)
DEPRECATED_SETTING_REASON = "已退役：无运行时消费方（HS-19 R7/R8），读取与写入均显式拒绝"


class DeprecatedSettingError(ValueError):
    """访问已退役的记忆配置键/分组（显式拒绝，不静默回退默认值）。"""

# ---------------------------------------------------------------------------
# 参数 Schema：定义所有可调参数的元信息
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ParamSchema:
    """单个参数的 schema"""
    key: str            # 如 "temperature.decay_rate"
    default: Any        # 默认值
    param_type: str     # "float" | "int" | "bool"
    min_val: Optional[float] = None
    max_val: Optional[float] = None
    description: str = ""
    # 前端 i18n 语言包键（memorySettings.param<首词小写 camelCase key>，两层 camelCase 约定）。
    # description 仅为兼容回退（未接入 i18n 的消费方仍可用）。
    desc_key: str = ""


# 所有可调参数 schema — 单一事实源
PARAM_SCHEMAS: List[ParamSchema] = [
    # ---- temperature: 记忆温度衰减（核心域 [0, 100]）----
    ParamSchema("temperature.decay_rate", 0.1, "float", 0.0, 1.0,
                "记忆温度衰减速率（每小时）",
                desc_key="memorySettings.paramtemperatureDecayRate"),
    ParamSchema("temperature.min", 0.0, "float", 0.0, 100.0,
                "记忆温度下限（衰减夹取下界）",
                desc_key="memorySettings.paramtemperatureMin"),
    ParamSchema("temperature.max", 100.0, "float", 0.0, 100.0,
                "记忆温度上限（检索提升/衰减夹取上界）",
                desc_key="memorySettings.paramtemperatureMax"),

    # ---- compression: 记忆压缩 ----
    ParamSchema("compression.similarity_threshold", 0.7, "float", 0.0, 1.0,
                "语义压缩相似度阈值（compress_low_value_memories 语义合并）",
                desc_key="memorySettings.paramcompressionSimilarityThreshold"),
    ParamSchema("compression.max_memories_per_group", 10, "int", 1, 100,
                "每组最大记忆数（压缩合并单组上限）",
                desc_key="memorySettings.paramcompressionMaxMemoriesPerGroup"),
    ParamSchema("compression.time_window_hours", 24, "int", 1, 720,
                "聚合时间窗口（小时）（压缩候选的时间分组）",
                desc_key="memorySettings.paramcompressionTimeWindowHours"),
    ParamSchema("compression.importance_threshold", 0.3, "float", 0.0, 1.0,
                "低重要性记忆阈值（importance/100 低于此值进入压缩候选）",
                desc_key="memorySettings.paramcompressionImportanceThreshold"),
    ParamSchema("compression.enable_llm_compression", True, "bool", None, None,
                "是否启用 LLM 辅助压缩（需配置 LLM 后生效，否则用规则合并）",
                desc_key="memorySettings.paramcompressionEnableLlmCompression"),

    # ---- threshold: 多通道激活阈值 ----
    ParamSchema("threshold.default", 0.3, "float", 0.0, 1.0,
                "通道激活默认阈值（MoE 记忆路由 activation_threshold）",
                desc_key="memorySettings.paramthresholdDefault"),

    # ---- graph: 图遍历参数 ----
    ParamSchema("graph.min_strength", 0.15, "float", 0.0, 1.0,
                "图遍历最小强度（traverse_relations 过滤弱关系）",
                desc_key="memorySettings.paramgraphMinStrength"),
    ParamSchema("graph.beam_width", 3, "int", 1, 20,
                "beam search 宽度（traverse_relations method=beam 时使用）",
                desc_key="memorySettings.paramgraphBeamWidth"),

    # ---- vector_search: 向量搜索 ----
    ParamSchema("vector_search.cache_max_size", 1000, "int", 10, 100000,
                "查询缓存上限（MoE 专家下钻 L0 缓存容量）",
                desc_key="memorySettings.paramvectorSearchCacheMaxSize"),
    ParamSchema("vector_search.moe_index_limit", 20000, "int", 500, 1000000,
                "MoE 语义向量索引覆盖上限（条）。后台线程按温度优先渐进索引全库，"
                "每条约 9ms 耗时、~0.2MB 内存，上调前请评估资源",
                desc_key="memorySettings.paramvectorSearchMoeIndexLimit"),

    # ---- manager: 记忆管理器默认值 ----
    # 默认 65（2026-09-08 温度死锁修复）：原默认 100 ≥ 高温不衰减阈值 80，
    # 新记忆从未进入衰减曲线工作区（真库实测 182/183 恒温 100.0），
    # 热点页签=全量页签。65 落在衰减工作区（40~80），留存靠访问回升。
    ParamSchema("manager.new_memory_temperature", 65.0, "float", 0.0, 1000.0,
                "新记忆初始温度",
                desc_key="memorySettings.parammanagerNewMemoryTemperature"),
    ParamSchema("manager.new_memory_importance", 50.0, "float", 0.0, 1000.0,
                "新记忆初始重要性",
                desc_key="memorySettings.parammanagerNewMemoryImportance"),
    ParamSchema("manager.hot_memories_threshold", 80.0, "float", 0.0, 1000.0,
                "高温记忆过滤阈值",
                desc_key="memorySettings.parammanagerHotMemoriesThreshold"),
    ParamSchema("manager.crystallize_cycles", 3, "int", 1, 100,
                "记忆结晶所需晋升周期数（硬信号持续命中 N 轮后固化为结晶记忆）",
                desc_key="memorySettings.parammanagerCrystallizeCycles"),
    ParamSchema("manager.decay_hours", 1.0, "float", 0.1, 24.0,
                "衰减周期（小时）（保留参数：当前贝叶斯曲线按天 idle 计算，不直接消费）",
                desc_key="memorySettings.parammanagerDecayHours"),
    ParamSchema("manager.decay_rate", 1.0, "float", 0.0, 10.0,
                "衰减速率（保留参数：当前贝叶斯曲线通过曲线因子计算，不直接消费）",
                desc_key="memorySettings.parammanagerDecayRate"),

    # ---- llm: 生成参数（2026-09-10 自系统设置大模型 tab 迁入；全局默认语义）----
    ParamSchema("llm.temperature", 0.7, "float", 0.0, 2.0,
                "全局默认生成温度——Agent 未显式配置温度时使用（agent 表单显式值优先）",
                desc_key="memorySettings.paramllmTemperature"),

    # ---- proactive_recall: 主动回忆（定时巩固 + 上下文/任务触发）----
    ParamSchema("proactive_recall.enabled", True, "bool", None, None,
                "是否启用主动回忆（睡眠期定时巩固与上下文/任务触发召回的总开关）",
                desc_key="memorySettings.paramproactiveRecallEnabled"),
    ParamSchema("proactive_recall.temperature_boost", 5.0, "float", 0.0, 100.0,
                "定时回忆巩固的单次升温量（模拟想起，弱于真实访问的 temperature.access_boost）",
                desc_key="memorySettings.paramproactiveRecallTemperatureBoost"),
    ParamSchema("proactive_recall.important_interval_days", 3, "int", 1, 365,
                "重要记忆的定时回忆闲置阈值（天）——超过即进入巩固候选",
                desc_key="memorySettings.paramproactiveRecallImportantIntervalDays"),
    ParamSchema("proactive_recall.normal_interval_days", 7, "int", 1, 365,
                "普通记忆的定时回忆闲置阈值（天）——超过即进入巩固候选",
                desc_key="memorySettings.paramproactiveRecallNormalIntervalDays"),
    ParamSchema("proactive_recall.max_context_recall", 10, "int", 1, 50,
                "上下文触发回忆单轮最大带出条数",
                desc_key="memorySettings.paramproactiveRecallMaxContextRecall"),
    ParamSchema("proactive_recall.emotion_min_intensity", 0.5, "float", 0.0, 1.0,
                "情感触发回忆的最低当前情感强度（低于此值不触发情感共鸣召回）",
                desc_key="memorySettings.paramproactiveRecallEmotionMinIntensity"),
    # ---- recall: 召回通道与温度梯度（D7/D8 评测调优域）----
    ParamSchema("recall.temp_channel_relevance_floor", 0.6, "float", 0.0, 1.0,
                "温度通道相关性门限——候选热记忆与查询的嵌入相似度须≥此值才注入融合"
                "（D8：热而无关的记忆不得挤掉相关命中）",
                desc_key="memorySettings.paramrecallTempChannelRelevanceFloor"),
    ParamSchema("recall.hit_gain", 0.25, "float", 0.0, 1.0,
                "召回命中比例回温系数（T += (100−T)×k，D5-R2）",
                desc_key="memorySettings.paramrecallHitGain"),
    ParamSchema("recall.hot_limit", 500, "int", 0, 1000000,
                "启动热层装载上限（0=关闭分层全量装载，批二）",
                desc_key="memorySettings.paramrecallHotLimit"),
]


# ---------------------------------------------------------------------------
# MemorySettingsConfig — 单例配置中心
# ---------------------------------------------------------------------------

class MemorySettingsConfig:
    """
    记忆系统统一配置。

    使用方式:
        cfg = get_memory_settings()
        decay = cfg.get("temperature.decay_rate")  # → 0.1
        cfg.update({"temperature.decay_rate": 0.2})
        cfg.save()
    """

    _instance: Optional["MemorySettingsConfig"] = None
    _lock = threading.Lock()

    def __init__(self, data_dir: str = ""):

        self._data_dir = callerPath(data_dir)
        self._file_path = self._data_dir / "memory_settings.json"
        self._values: Dict[str, Any] = {}
        self._write_lock = threading.Lock()
        self._load()

    # -- 单例 --

    @classmethod
    def get_instance(cls, data_dir: str = "") -> "MemorySettingsConfig":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(data_dir)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._lock:
            cls._instance = None

    # -- 公开 API --

    def get(self, key: str, default: Any = None) -> Any:
        """读取单个参数值（退役键显式报错，不再静默回默认）。"""
        if key in _DEPRECATED_KEY_SET:
            raise DeprecatedSettingError(
                f"配置键 {key} {DEPRECATED_SETTING_REASON}"
            )
        if key in self._values:
            return self._values[key]
        # 回退到 schema 默认值
        for s in PARAM_SCHEMAS:
            if s.key == key:
                return s.default
        return default

    def get_all(self) -> Dict[str, Any]:
        """读取所有参数（合并 schema 默认 + 用户覆盖）"""
        result = {}
        for s in PARAM_SCHEMAS:
            result[s.key] = self._values.get(s.key, s.default)
        return result

    def get_section(self, section: str) -> Dict[str, Any]:
        """读取某个分组的所有参数，如 get_section("temperature")。

        整组退役的分组显式报错（不返回空 dict 假成功）。
        """
        if section in _DEPRECATED_SECTION_SET:
            raise DeprecatedSettingError(
                f"配置分组 {section} {DEPRECATED_SETTING_REASON}"
            )
        prefix = section + "."
        result = {}
        for s in PARAM_SCHEMAS:
            if s.key.startswith(prefix):
                result[s.key] = self._values.get(s.key, s.default)
        return result

    def get_schema(self) -> List[Dict[str, Any]]:
        """返回所有参数的 schema（供 API 返回）"""
        return [
            {
                "key": s.key,
                "default": s.default,
                "type": s.param_type,
                "min": s.min_val,
                "max": s.max_val,
                "description": s.description,
                "desc_key": s.desc_key,
                "current": self._values.get(s.key, s.default),
            }
            for s in PARAM_SCHEMAS
        ]

    def update(self, updates: Dict[str, Any]) -> List[str]:
        """
        批量更新参数。返回成功更新的 key 列表。
        校验类型、范围；无效值跳过并记录 warning。
        含退役键时整批显式拒绝（DeprecatedSettingError，不部分落值）。
        """
        retired = sorted(key for key in updates if key in _DEPRECATED_KEY_SET)
        if retired:
            raise DeprecatedSettingError(
                f"拒绝写入已退役配置键 {retired}：{DEPRECATED_SETTING_REASON}"
            )
        schema_map = {s.key: s for s in PARAM_SCHEMAS}
        updated = []
        for key, value in updates.items():
            if key not in schema_map:
                logger.warning("Unknown memory setting key: %s", key)
                continue
            s = schema_map[key]
            # 类型校验
            if s.param_type == "float" and not isinstance(value, (int, float)):
                logger.warning("Type mismatch for %s: expected float, got %s", key, type(value).__name__)
                continue
            if s.param_type == "int" and not isinstance(value, int):
                logger.warning("Type mismatch for %s: expected int, got %s", key, type(value).__name__)
                continue
            if s.param_type == "bool" and not isinstance(value, bool):
                logger.warning("Type mismatch for %s: expected bool, got %s", key, type(value).__name__)
                continue
            # 范围校验（跳过 bool，因为 bool 是 int 子类）
            if s.param_type != "bool" and s.min_val is not None and isinstance(value, (int, float)) and value < s.min_val:
                logger.warning("Value %s for %s below min %s", value, key, s.min_val)
                continue
            if s.param_type != "bool" and s.max_val is not None and isinstance(value, (int, float)) and value > s.max_val:
                logger.warning("Value %s for %s above max %s", value, key, s.max_val)
                continue
            self._values[key] = value
            updated.append(key)
        return updated

    def save(self) -> None:
        """持久化到 JSON 文件"""
        with self._write_lock:
            try:
                self._data_dir.mkdir(parents=True, exist_ok=True)
                with open(self._file_path, "w", encoding="utf-8") as f:
                    json.dump(self._values, f, indent=2, ensure_ascii=False)
                logger.info("Memory settings saved to %s", self._file_path)
            except Exception as e:
                logger.error("Failed to save memory settings: %s", e)

    def reset(self, keys: Optional[List[str]] = None) -> None:
        """
        重置参数。keys=None 重置全部，否则只重置指定 key；退役键显式拒绝。
        """
        if keys is None:
            self._values.clear()
        else:
            retired = sorted(key for key in keys if key in _DEPRECATED_KEY_SET)
            if retired:
                raise DeprecatedSettingError(
                    f"拒绝重置已退役配置键 {retired}：{DEPRECATED_SETTING_REASON}"
                )
            for k in keys:
                self._values.pop(k, None)

    def reset_and_save(self, keys: Optional[List[str]] = None) -> None:
        """重置并保存"""
        self.reset(keys)
        self.save()

    def update_and_save(self, updates: Dict[str, Any]) -> List[str]:
        """更新并保存"""
        updated = self.update(updates)
        if updated:
            self.save()
        return updated

    # -- 内部 --

    def _load(self) -> None:
        """从 JSON 文件加载（存量退役键告警并丢弃，不参与读写面）。"""
        if self._file_path.exists():
            try:
                with open(self._file_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if not isinstance(loaded, dict):
                    raise ValueError("memory_settings.json 顶层必须为对象")
                retired = sorted(key for key in loaded if key in _DEPRECATED_KEY_SET)
                if retired:
                    logger.warning(
                        "memory_settings 含已退役键（无运行时消费方，忽略并在下次保存清除）: %s",
                        retired,
                    )
                self._values = {
                    key: value for key, value in loaded.items()
                    if key not in _DEPRECATED_KEY_SET
                }
                logger.info("Memory settings loaded from %s (%d overrides)",
                            self._file_path, len(self._values))
            except Exception as e:
                logger.warning("Failed to load memory settings from %s: %s",
                               self._file_path, e)
                self._values = {}
        else:
            self._values = {}


# ---------------------------------------------------------------------------
# 便捷函数
# ---------------------------------------------------------------------------

def get_memory_settings(data_dir: str = "") -> MemorySettingsConfig:
    """获取记忆系统配置单例"""
    return MemorySettingsConfig.get_instance(data_dir)


def reset_memory_settings() -> None:
    """重置单例（测试用）"""
    MemorySettingsConfig.reset_instance()
