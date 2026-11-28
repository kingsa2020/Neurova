"""MemoryManager 情感状态、时间线与传导工具族。"""
from __future__ import annotations

import datetime
import json
from typing import Any, Dict, List, Optional, Tuple

from neurova.cognitive_layers.memory_layer.models import EmotionType
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["MemoryEmotionMixin"]


class MemoryEmotionMixin:
    _TIMELINE_RANGES: Dict[str, Tuple[str, int]] = {
        "24h": ("hour", 24),
        "7d": ("day", 7),
        "30d": ("day", 30),
        "90d": ("week", 13),
    }
    _TIMELINE_DEFAULT_RANGE = "7d"
    _TIMELINE_EXCERPT_LIMIT = 80

    @property
    def emotion_module(self):
        """情感模块"""
        return self._emotion_module


    def analyze_emotion(self, text: str) -> Dict[str, Any]:
        """分析文本情感（P-2 修复: 返回 {score, tags} 字典, 委托到 EmotionModule.analyze_text_emotion）

        Args:
            text: 待分析文本

        Returns:
            {"score": float, "tags": List[str]}
            - score: 情感强度 0.0-1.0 (取自 EmotionState.intensity)
            - tags: 情感标签列表 (含 primary_emotion.value)
        """
        if not text:
            return {"score": 0.0, "tags": []}
        try:
            emotion = self._emotion_module.analyze_text_emotion(text)
            tags = [emotion.primary_emotion.value] if emotion.primary_emotion else []
            return {"score": float(emotion.intensity), "tags": tags}
        except Exception as e:
            logger.warning("analyze_emotion failed: %s", e)
            return {"score": 0.0, "tags": []}


    def get_emotion_summary(self) -> Dict[str, Any]:
        """获取情感摘要（委托到 EmotionModule.get_stats）"""
        return self._emotion_module.get_stats()


    def get_emotion_distribution(self) -> Dict[str, float]:
        """获取情感分布（委托到 EmotionModule.get_stats）"""
        return self._emotion_module.get_stats().get("emotion_distribution", {})


    def get_emotion_timeline(self, range_key: str = _TIMELINE_DEFAULT_RANGE) -> Dict[str, Any]:
        """情绪变化时间轴：按时间桶聚合带符号效价（正=积极情绪，负=消极情绪）。

        时间源取 memories.created_at —— 情感标注与记忆写入由同一条链产生，
        写入时刻即情绪事件时刻，因此不必给 memory_emotions 补时间列。
        只有 emotion_module 的标注行才算情绪事件：memories.emotion 列的 DDL 默认值
        就是 'neutral'，"没分析过"与"判为中性"不可区分，计入会让未标注记忆把曲线拽向 0。
        无事件的桶 valence=None：把"没发生情绪"画成 0 会被读成"中性"。
        """
        resolved = range_key if range_key in self._TIMELINE_RANGES else self._TIMELINE_DEFAULT_RANGE
        unit, bucket_count = self._TIMELINE_RANGES[resolved]

        starts = self._timeline_bucket_starts(unit, bucket_count)
        index_by_bucket = {
            self._timeline_bucket_key(start, unit): i for i, start in enumerate(starts)
        }
        points: List[Dict[str, Any]] = [
            {
                "ts": int(start.timestamp()),
                "label": self._timeline_label(start, unit),
                "valence": None,
                "count": 0,
                "peak_emotion": None,
                "peak_intensity": None,
                "excerpt": "",
            }
            for start in starts
        ]
        weighted = [0.0] * bucket_count
        weights = [0.0] * bucket_count
        peak_strength = [-1.0] * bucket_count

        # P2 §3.3-1（M-06 口径）：快照持锁（点名漏网点 :3281）
        with self._lock:
            timelineSnapshot = list(self._memories.values())
        for mem in timelineSnapshot:
            index = index_by_bucket.get(
                self._timeline_bucket_key(self._to_local_time(mem.created_at), unit)
            )
            if index is None:
                continue  # 窗口外
            sample = self._timeline_sample(mem)
            if sample is None:
                continue  # 无情绪标注 → 不是情绪事件
            valence, intensity, emotion_value = sample
            weighted[index] += valence * intensity
            weights[index] += intensity
            points[index]["count"] += 1
            strength = abs(valence) * intensity
            if strength > peak_strength[index]:
                peak_strength[index] = strength
                points[index]["peak_emotion"] = emotion_value
                points[index]["peak_intensity"] = intensity
                points[index]["excerpt"] = self._timeline_excerpt(mem.content)

        for i, point in enumerate(points):
            if point["count"]:
                point["valence"] = (
                    round(weighted[i] / weights[i], 4) if weights[i] > 0 else 0.0
                )

        return {"range": resolved, "bucket": unit, "points": points}


    def _timeline_sample(self, mem) -> Optional[Tuple[float, float, str]]:
        """该记忆的情绪样本 (效价, 强度, 情绪值)；无标注行返回 None。"""
        state = self._emotion_module.get_emotion(mem.id) if self._emotion_module else None
        if state is None:
            return None
        return float(state.valence), float(state.intensity), state.primary_emotion.value


    @staticmethod
    def _to_local_time(moment: datetime.datetime) -> datetime.datetime:
        """aware（UTC 存量）→ 本地 naive；无 tzinfo 的存量按本地看待。"""
        if moment.tzinfo is not None:
            return moment.astimezone().replace(tzinfo=None)
        return moment


    def _timeline_bucket_starts(self, unit: str, count: int) -> List[datetime.datetime]:
        now = datetime.datetime.now().replace(tzinfo=None)
        if unit == "hour":
            base = now.replace(minute=0, second=0, microsecond=0)
            step = datetime.timedelta(hours=1)
        elif unit == "week":
            base = (now - datetime.timedelta(days=now.weekday())).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            step = datetime.timedelta(days=7)
        else:
            base = now.replace(hour=0, minute=0, second=0, microsecond=0)
            step = datetime.timedelta(days=1)
        return [base - step * (count - 1 - i) for i in range(count)]


    @staticmethod
    def _timeline_bucket_key(
        moment: datetime.datetime, unit: str
    ) -> datetime.datetime:
        if unit == "hour":
            return moment.replace(minute=0, second=0, microsecond=0)
        day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
        if unit == "week":
            return day - datetime.timedelta(days=day.weekday())
        return day


    @staticmethod
    def _timeline_label(start: datetime.datetime, unit: str) -> str:
        return start.strftime("%H:00") if unit == "hour" else start.strftime("%m-%d")


    def _timeline_excerpt(self, content: str) -> str:
        text = " ".join((content or "").split())
        if len(text) <= self._TIMELINE_EXCERPT_LIMIT:
            return text
        return text[: self._TIMELINE_EXCERPT_LIMIT] + "…"


    def update_emotional_state(self, state) -> Dict[str, Any]:
        """更新情感状态（P-2 修复: 接受 dict 或 str）

        Args:
            state: 情感状态。两种模式：
                   (1) dict: 如 {"joy": 0.8, "sadness": 0.1} — 直接合并到 emotion_module 当前状态
                   (2) str: 文本 — 委托到 analyze_text_emotion 分析后更新

        Returns:
            更新后的情感状态 dict
        """
        if isinstance(state, dict):
            # dict 模式: 合并情感状态到 emotion_module
            try:
                from neurova.cognitive_layers.memory_layer.modules.emotion_module import (
                    EMOTION_VALENCE,
                    EmotionState,
                    EmotionType,
                )
                # 找出最高强度的情感作为 primary
                emotion_map = {e.value: e for e in EmotionType}
                primary = EmotionType.NEUTRAL
                max_intensity = 0.0
                for key, value in state.items():
                    etype = emotion_map.get(key.lower())
                    if etype and isinstance(value, (int, float)) and value > max_intensity:
                        primary = etype
                        max_intensity = float(value)
                if max_intensity == 0.0:
                    intensity = 0.3
                    valence = 0.0
                    arousal = 0.2
                else:
                    intensity = min(1.0, max_intensity)
                    arousal_map = {
                        EmotionType.JOY: 0.6, EmotionType.SADNESS: 0.3,
                        EmotionType.ANGER: 0.8, EmotionType.FEAR: 0.7,
                        EmotionType.SURPRISE: 0.9, EmotionType.NEUTRAL: 0.2,
                    }
                    valence = EMOTION_VALENCE.get(primary.value, 0.0)
                    arousal = arousal_map.get(primary, 0.5)
                emotion = EmotionState(
                    primary_emotion=primary,
                    intensity=intensity,
                    valence=valence,
                    arousal=arousal,
                )
                # 记录到 emotion_module (用一个固定 key 表示当前状态)
                self._emotion_module.set_emotion("_current_state", emotion)
                return emotion.to_dict()
            except Exception as e:
                logger.warning("update_emotional_state(dict) failed: %s", e)
                return {}
        # str 模式: 委托到 analyze_text_emotion
        emotion = self._emotion_module.analyze_text_emotion(state)
        return emotion.to_dict()


    def get_emotional_state(self) -> Dict[str, Any]:
        """获取当前情感状态（委托到 EmotionModule.get_feedback）"""
        return self._emotion_module.get_feedback()


    def get_dominant_emotion(self) -> tuple:
        """获取主导情感（P-2 修复: 返回 (emotion_str, score_float) tuple）

        Returns:
            (emotion_str, score): 主导情感字符串及其强度分数
            无数据时返回 ("neutral", 0.0)
        """
        distribution = self._emotion_module.get_stats().get("emotion_distribution", {})
        if not distribution:
            return ("neutral", 0.0)
        emotion_str = max(distribution, key=distribution.get)
        score = float(distribution[emotion_str])
        return (emotion_str, score)


    def get_emotion_bias(self) -> float:
        """获取情感偏置（委托到 EmotionModule._emotion_weight）"""
        return self._emotion_module._emotion_weight


    def apply_emotion_to_temperature(self, base_temp: float) -> float:
        """应用情感到温度（委托到 EmotionModule，无记忆上下文时返回原值）"""
        return base_temp


    def apply_emotion_to_style(self, text: str) -> str:
        """应用情感到风格（委托到 EmotionModule，无风格转换时返回原文本）"""
        return text


    def get_emotion_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取情感历史（委托到 EmotionModule，模块未维护历史时返回空列表）"""
        return []


    def reset_emotion_to_baseline(self) -> None:
        """重置情感到基线（委托到 EmotionModule，无状态重置时为 no-op）"""
        return None


    def merge_with_user_emotion(self, user_text: str) -> Dict[str, Any]:
        """合并用户情感（委托到 EmotionModule.analyze_text_emotion）"""
        emotion = self._emotion_module.analyze_text_emotion(user_text)
        return emotion.to_dict()


    def get_memories_by_emotion(self, emotion: str, limit: int = 10,
                               min_intensity: float = 0.3) -> List[Dict[str, Any]]:
        """获取带有特定情感的记忆

        `min_intensity` 默认 0.3 = 收口前写死的那一版读数，不改变既有口径；
        调用方（HTTP 面的 `min_score`）显式给值时才放宽/收紧。
        """
        if not self._emotion_module:
            return []

        from neurova.cognitive_layers.memory_layer.modules.emotion_module import EmotionType

        try:
            emotion_type = EmotionType(emotion)
        except ValueError:
            return []

        memory_ids = self._emotion_module.get_emotional_memories(
            emotion_type=emotion_type,
            min_intensity=min_intensity,
            limit=limit,
        )

        # 将 memory_id 转为完整的记忆字典
        results = []
        # P2 §3.3-1（M-06 口径）：基集快照持锁（点名漏网点 :4579）
        with self._lock:
            mems = [self._memories.get(mid) for mid in memory_ids]
        for mem in mems:
            if mem:
                mem_dict = mem.to_dict()
                # 附加情感信息
                emotion_state = self._emotion_module.get_emotion(mem.id)
                if emotion_state:
                    mem_dict["emotion_state"] = emotion_state.to_dict()
                results.append(mem_dict)

        return results


    def _ensure_emotion_conduction(self):
        """懒装配记忆间情感传导模块（快照存在则先恢复）"""
        if getattr(self, "_emotion_conduction", None) is None:
            from neurova.cognitive_layers.memory_layer.modules.emotion_conduction_module import (
                EmotionConductionModule,
            )

            self._emotion_conduction = EmotionConductionModule()
            self._emotion_conduction.init()
            self._restore_emotion_conduction_snapshot()
        return self._emotion_conduction


    def _emotion_conduction_snapshot_path(self):
        """快照落点：持久库同目录的 emotion_conduction_snapshot.json"""
        from pathlib import Path

        db_path = getattr(self, "_persist_db_path", None)
        if not db_path:
            return None
        return Path(db_path).parent / "emotion_conduction_snapshot.json"


    def flush_emotion_conduction(self) -> bool:
        """把记忆间情感传导状态落盘（JSON 快照；写操作与 close() 时刷新）"""
        path = self._emotion_conduction_snapshot_path()
        if path is None:
            return False
        try:
            path.write_text(
                json.dumps(self._ensure_emotion_conduction().snapshot(), ensure_ascii=False),
                encoding="utf-8",
            )
            return True
        except Exception as e:  # noqa: BLE001 - 观测副路径失败不影响主流程
            logger.warning("情感传导快照落盘失败: %s", e)
            return False


    def _restore_emotion_conduction_snapshot(self) -> None:
        """从快照恢复（文件缺失/损坏时静默跳过，按空图起步）"""
        path = self._emotion_conduction_snapshot_path()
        if path is None or not path.is_file():
            return
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            self._emotion_conduction.restore(state)
            logger.info("情感传导快照已恢复（%s 条情感值）", len(state.get("emotion_values", {})))
        except Exception as e:  # noqa: BLE001 - 恢复失败按空图起步
            logger.warning("情感传导快照恢复失败: %s", e)


    def set_memory_emotion(self, memory_id: str, emotion_value: float) -> None:
        """设置记忆情感值（[-1,1]），并刷新传导快照"""
        self._ensure_emotion_conduction().set_emotion(memory_id, emotion_value)
        self.flush_emotion_conduction()


    def get_memory_emotion(self, memory_id: str) -> float:
        """读取记忆情感值"""
        return self._ensure_emotion_conduction().get_emotion(memory_id)


    def add_memory_association(self, memory_id_1: str, memory_id_2: str) -> None:
        """显式建立记忆间关联（关系面 add_relation 亦会自动回流）"""
        self._ensure_emotion_conduction().add_association(memory_id_1, memory_id_2)
        self.flush_emotion_conduction()


    def conduct_memory_emotion(self, source_id: str, emotion_value: float) -> Dict[str, Any]:
        """从源记忆沿关联图 BFS 传导情感（衰减+加权融合），返回受影响记忆及新值"""
        affected = self._ensure_emotion_conduction().conduct_emotion(source_id, emotion_value)
        self.flush_emotion_conduction()
        return affected


    def getMemoryIdsByEmotionPolarity(self, polarity: str, threshold: float = 0.3, limit: int = 10) -> List[str]:
        """按情感极性检索记忆 ID（positive/negative/neutral）。

        命名与 `get_memories_by_emotion`（按情绪类型返回完整记忆字典，服务
        /api/v1/memory/emotion 端点）刻意区分：此前的同名第二定义把前者遮蔽，
        导致情绪类型检索恒走极性分支返回空——已按单一事实源收口（2026-11-14）。
        """
        module = self._ensure_emotion_conduction()
        if polarity == "positive":
            return module.get_positive_memories(threshold, limit)
        if polarity == "negative":
            return module.get_negative_memories(-abs(threshold), limit)
        return module.get_neutral_memories(abs(threshold), limit)


    def get_emotion_conduction_stats(self) -> Dict[str, Any]:
        """情感传导模块统计"""
        return self._ensure_emotion_conduction().get_stats()
