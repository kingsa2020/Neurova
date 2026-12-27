"""MemoryManager 温度生命周期、压缩、遗忘恢复与关闭工具族。"""
from __future__ import annotations

import datetime
import time
from typing import Any, Dict, List, Optional

from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName
from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol
from neurova.cognitive_layers.memory_layer.models import EmotionType, LifecycleStage
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ['MemoryLifecycleMixin']




# TemperatureEngine._determine_stage 返回的字符串 → LifecycleStage 枚举映射
# 注意：temperature 模块用 'secondary'/'deleted'，LifecycleStage 用 'consolidated'/'forgotten'
_STAGE_STRING_TO_ENUM = {
    "active": LifecycleStage.ACTIVE,
    "secondary": LifecycleStage.ACTIVE,        # secondary 表示仍可用，归到 ACTIVE
    "consolidated": LifecycleStage.CONSOLIDATED,
    "archived": LifecycleStage.ARCHIVED,
    "deleted": LifecycleStage.FORGOTTEN,        # deleted 表示已遗忘
    "forgotten": LifecycleStage.FORGOTTEN,
    "crystallized": LifecycleStage.CRYSTALLIZED,
}



def _map_lifecycle_stage(stage_str: str) -> Optional[LifecycleStage]:
    """将 TemperatureEngine 返回的阶段字符串映射到 LifecycleStage 枚举

    Args:
        stage_str: temperature 模块返回的阶段字符串（'active'/'secondary'/'archived'/'deleted' 等）

    Returns:
        对应的 LifecycleStage 枚举值；未识别的字符串返回 None（保持原阶段不变）
    """
    return resolveManagerSymbol(globals(), "_STAGE_STRING_TO_ENUM").get(stage_str)


class MemoryLifecycleMixin:
    def flush_buffer(self) -> int:
        """刷新缓冲区

        BUG-1 修复: 原 _write_queue = None 永不赋值, 导致永远返回 0。
        现委托到 _ensure_buffer_module().flush()（与 flush_all_pending_updates 一致）。
        """
        try:
            module = self._ensure_buffer_module()
            return module.flush()
        except Exception as e:
            logger.warning("flush_buffer failed: %s", e)
            return 0

    def get_buffer_stats(self) -> Dict[str, Any]:
        """获取缓冲区统计"""
        return {"buffer_size": 0, "pending_writes": 0}

    def update_memory_temperature(self, memory_id: str, interaction_type: str = "recall") -> bool:
        """更新记忆温度

        BUG-7 修复: 加 self._lock 保护读路径。
        Bug 7 修复: touch() 后必须持久化, 否则重启后温度/访问次数丢失。
        """
        with self._lock:
            mem = self._memories.get(memory_id)
            if not mem:
                return False
            mem.touch()
            self._persist_memory(mem)
            return True

    def run_decay_cycle(
        self,
        hours: float = 1.0,
        rate: float = 1.0,
        max_memories: Optional[int] = None,
        min_interval_seconds: float = 0.0,
        scoped: bool = False,
    ) -> int:
        """运行温度衰减周期 — 应用 TemperatureEngine.on_decay 贝叶斯遗忘曲线

        Bug 2 修复：原实现直接调 Memory.decay()（简单线性 temp -= rate*hours），
        完全绕过 TemperatureEngine.on_decay 的贝叶斯曲线（curve_factor/emotion_protect/
        saturation/importance_weight/relation_protection/important_protection）。

        贝叶斯特性：
          - 固化记忆（lifecycle_stage=CRYSTALLIZED）不衰减
          - 高温记忆（>=80）不衰减
          - 今天访问过的记忆（days_idle < 1.0）不衰减
          - 衰减后根据 _determine_stage 更新 lifecycle_stage

        Bug 5 关联：加 RLock 保护遍历与修改，保证线程安全。

        Args:
            hours: 保留参数（贝叶斯曲线使用 days_idle，不直接使用 hours）
            rate:  保留参数（贝叶斯曲线通过 curve_factor 等因子调整，不直接使用 rate）
            max_memories: 单次处理上限（防 116 万条全量阻塞事件循环），None=不限制
            min_interval_seconds: 节流窗口（秒），距上次运行不足此值时跳过，0=不节流

        Returns:
            处理的记忆数量
        """
        # 节流检查：距上次运行不足 min_interval_seconds 时跳过
        if min_interval_seconds > 0 and self._last_decay_at is not None:
            elapsed = time.monotonic() - self._last_decay_at
            if elapsed < min_interval_seconds:
                logger.debug(
                    "run_decay_cycle 节流跳过: 距上次 %.1fs < %.1fs",
                    elapsed,
                    min_interval_seconds,
                )
                return 0

        # 延迟导入避免循环依赖
        from datetime import datetime, timezone
        from neurova.cognitive_layers.memory_layer.temperature import TemperatureEngine

        # 衰减参数配置化（memory-settings 配置页）: temperature.decay_rate /
        # temperature.min / temperature.max，默认 0.1/0/100 与历史一致。
        # 每轮新建引擎实例，改配置即时生效。
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )

        _cfg = get_memory_settings()
        engine = TemperatureEngine(
            base_decay_rate=float(_cfg.get("temperature.decay_rate", 0.1)),
            temp_min=float(_cfg.get("temperature.min", 0.0)),
            temp_max=float(_cfg.get("temperature.max", 100.0)),
        )
        now = datetime.now(timezone.utc)
        count = 0
        changed: List[Any] = []

        # 加锁保护遍历与修改（Bug 5 关联）
        with self._lock:
            # 用 list() 复制视图，避免迭代过程中其他线程修改 dict 抛 RuntimeError
            all_items = list(self._memories.values())
            if scoped:
                from neurova.collaboration.memory_scope import scope_from_metadata

                activeScope = self._eff_chat_scope()
                all_items = [
                    memory for memory in all_items
                    if self.isOwnedByRequestScope(memory)
                    and scope_from_metadata(memory.metadata) == activeScope
                ]

            # 有界处理：轮询游标选 max_memories 条，避免全量阻塞事件循环
            if max_memories is not None and max_memories > 0 and len(all_items) > max_memories:
                n = len(all_items)
                start = self._decay_cursor % n
                items = [all_items[(start + i) % n] for i in range(max_memories)]
                self._decay_cursor = (start + max_memories) % n
            else:
                items = all_items

            for mem in items:
                # 已删除/已遗忘记忆跳过
                if mem.temperature <= 0:
                    continue

                # 计算 days_idle（贝叶斯曲线的核心输入）
                last_accessed = mem.last_accessed_at or mem.created_at
                if last_accessed.tzinfo is None:
                    last_accessed = last_accessed.replace(tzinfo=timezone.utc)
                days_idle = max(0.0, (now - last_accessed).total_seconds() / 86400.0)

                # 计算 emotion_score（EmotionType → 0.0-1.0）
                # 简化映射：NEUTRAL=0.0，其他情感默认 0.5 中等强度
                # （真实强度需 emotion_module 分析，此处用类别信号已足够触发情感保护）
                emotion_score = 0.0 if mem.emotion == EmotionType.NEUTRAL else 0.5

                # 归一化 importance（0-100 → 0.0-1.0）
                importance_norm = max(0.0, min(1.0, float(mem.importance) / 100.0))

                # 检测固化状态
                is_crystallized = mem.lifecycle_stage == LifecycleStage.CRYSTALLIZED

                # 检测重要记忆（importance >= 80 或 metadata.is_important）
                # BUG-4 修复: 原表达式 `A or B if C else D` 在空 metadata 时
                # 高重要性记忆保护失效（返回 False）。改为显式括号 + `(metadata or {}) 防御 None。
                is_important = importance_norm >= 0.8 or bool(
                    (mem.metadata or {}).get("is_important", False)
                )

                # 调用 TemperatureEngine.on_decay 应用贝叶斯曲线
                result = engine.on_decay(
                    current_temp=mem.temperature,
                    days_idle=days_idle,
                    importance=importance_norm,
                    emotion_score=emotion_score,
                    recall_count=mem.access_count,
                    relation_count=0,  # 关联记忆数需 relation_manager，此处简化为 0
                    is_important=is_important,
                    is_crystallized=is_crystallized,
                )

                # 应用新温度
                mem.temperature = result["new_temp"]
                mem.updated_at = now

                # 更新生命周期阶段（temperature 字符串 → LifecycleStage 枚举）
                new_stage = resolveManagerSymbol(globals(), "_map_lifecycle_stage")(
                    result.get("lifecycle_stage", "")
                )
                if new_stage is not None:
                    mem.lifecycle_stage = new_stage

                # BUG-5 修复: 持久化温度/阶段变更到 SQLite（原实现不调用 _persist_memory）
                # 性能：逐条 _persist_memory 每条一次 commit/fsync，500 条记忆实测
                # 11-14s（还在 post-chat 响应路径上 await，直接拖后 done）；
                # 收集后走唯一批量入口 persist_memory_batch（单事务）——原实现
                # 把这一步做成了每条 commit，是尾延迟的主要来源。
                changed.append(mem)

                count += 1

            if changed:
                self.persist_memory_batch(changed)

        # 记录本次运行时间（节流窗口基准）
        self._last_decay_at = time.monotonic()

        return count

    def run_promotion_cycle(
        self,
        max_memories: Optional[int] = 500,
        min_interval_seconds: float = 0.0,
        *,
        scoped: bool = False,
        chat_scope: str = "direct",
    ) -> int:
        """运行记忆晋升周期 — 离线批量把达标记忆晋升为重要记忆

整理离线做，回复路径永不
        因记忆阻塞。确定性门控复用 TemperatureEngine.should_upgrade_to_
        important（温度>=80 / 召回>=10 / 情感>=0.7 / 关联>=5 任一硬信号）；
        唯一查询数从 metadata.unique_queries 读取（缺省退化 access_count）。

        晋升动作（幂等）：metadata.is_important=True + 温度强化至晋升底座
        （防晋升后立即被贝叶斯衰减降级）+ lifecycle 提升至 CONSOLIDATED
        （仅当当前为 ACTIVE）+ 持久化。

        与 run_decay_cycle 同纪律：RLock 保护、轮询游标有界处理、节流窗口。

        Returns:
            本次晋升的记忆数量
        """
        # 节流检查（同 run_decay_cycle 语义）
        if min_interval_seconds > 0 and getattr(self, "_last_promotion_at", None) is not None:
            elapsed = time.monotonic() - self._last_promotion_at
            if elapsed < min_interval_seconds:
                logger.debug(
                    "run_promotion_cycle 节流跳过: 距上次 %.1fs < %.1fs",
                    elapsed,
                    min_interval_seconds,
                )
                return 0

        from datetime import datetime, timezone

        from neurova.cognitive_layers.memory_layer.models import LifecycleStage
        from neurova.cognitive_layers.memory_layer.temperature import TemperatureEngine

        now = datetime.now(timezone.utc)
        promoted = 0

        with self._lock:
            all_items = list(self._memories.values())
            if scoped:
                from neurova.collaboration.memory_scope import scope_from_metadata

                all_items = [
                    mem for mem in all_items
                    if self.isOwnedByRequestScope(mem, False)
                    and scope_from_metadata(mem.metadata) == str(chat_scope or "direct")
                ]

            # 有界处理：轮询游标（与 decay 游标独立，互不挤占覆盖面）
            if max_memories is not None and max_memories > 0 and len(all_items) > max_memories:
                n = len(all_items)
                start = getattr(self, "_promotion_cursor", 0) % n
                items = [all_items[(start + i) % n] for i in range(max_memories)]
                self._promotion_cursor = (start + max_memories) % n
            else:
                items = all_items

            for mem in items:
                # 已结晶/已遗忘记忆跳过（结晶终态，幂等）
                if mem.lifecycle_stage in (LifecycleStage.CRYSTALLIZED, LifecycleStage.FORGOTTEN):
                    continue

                # 确定性门控（should_upgrade_to_important 硬信号）
                unique_queries = (mem.metadata or {}).get("unique_queries")
                recall_signal = (
                    int(unique_queries) if isinstance(unique_queries, (int, float)) else mem.access_count
                )
                emotion_score = 0.0 if mem.emotion == EmotionType.NEUTRAL else 0.5
                hits = TemperatureEngine.should_upgrade_to_important(
                    temperature=mem.temperature,
                    access_count=recall_signal,
                    emotion_score=emotion_score,
                    relation_count=0,
                )
                # T5：身份/偏好行视为硬信号——稳定事实优先常驻（睡眠归纳对
                # identity 簇的证据行打 is_identity 标；复用既有晋升/结晶
                # 机制，不动召回热路径）。
                if not hits and (mem.metadata or {}).get("is_identity"):
                    hits = True
                if not hits:
                    continue

                mem.metadata = dict(mem.metadata or {})
                already_important = bool(mem.metadata.get("is_important", False))

                # 结晶阈值 N（manager.crystallize_cycles，默认 3）：晋升本身
                # 计硬信号第 1 次命中，此后每轮命中 +1，累计 N 次固化。
                try:
                    from neurova.cognitive_layers.memory_layer.settings_config import (
                        get_memory_settings,
                    )

                    threshold = max(1, int(get_memory_settings().get("manager.crystallize_cycles", 3)))
                except Exception:
                    threshold = 3

                if not already_important:
                    # 晋升动作（硬信号第 1 次命中）
                    mem.metadata["is_important"] = True
                    mem.metadata["promoted_at"] = now.isoformat(timespec="seconds")
                    hit_count = 1
                    # 温度强化至晋升底座（>=80 门上不回落）
                    if mem.temperature < 80.0:
                        mem.temperature = 80.0
                    if mem.lifecycle_stage == LifecycleStage.ACTIVE:
                        mem.lifecycle_stage = LifecycleStage.CONSOLIDATED
                else:
                    # 结晶闭环（2026-09-08）：已晋升记忆继续满足硬信号 →
                    # 累计命中 N 次后走完 CONSOLIDATED→CRYSTALLIZED 最后一步。
                    hit_count = int(mem.metadata.get("upgrade_hits", 1)) + 1

                mem.metadata["upgrade_hits"] = hit_count
                if hit_count >= threshold:
                    mem.lifecycle_stage = LifecycleStage.CRYSTALLIZED
                    mem.metadata["crystallized_at"] = now.isoformat(timespec="seconds")
                    logger.info("记忆结晶: %s（硬信号命中 %d 次）", mem.id, hit_count)
                mem.updated_at = now
                self._persist_memory(mem)
                promoted += 1

        self._last_promotion_at = time.monotonic()
        if promoted:
            logger.info("记忆晋升完成: %s 条达标记忆已晋升", promoted)
        return promoted

    def get_crystallized(self, limit: int = 10, agent_wide: bool = False) -> List[Dict[str, Any]]:
        """获取固化记忆

        BUG-7 修复: 加 self._lock 保护读路径。
        agent_wide=True: agent 级浏览口径(管理页), 默认三层。
        """
        base = self._agent_memories() if agent_wide else self._scoped_memories()
        with self._lock:
            return [
                m.to_dict()
                for m in base
                if m.lifecycle_stage == LifecycleStage.CRYSTALLIZED
            ][:limit]

    def get_hot_memories(
        self, limit: int = 10, min_temperature: Optional[float] = None, agent_wide: bool = False
    ) -> List[Dict[str, Any]]:
        # 阈值配置化（memory-settings 配置页）: manager.hot_memories_threshold，
        # settings 默认 80.0 与历史硬编码一致；显式传参时优先于配置。
        if min_temperature is None:
            from neurova.cognitive_layers.memory_layer.settings_config import (
                get_memory_settings,
            )

            min_temperature = float(
                get_memory_settings().get("manager.hot_memories_threshold", 80.0)
            )
        return self.recall(
            limit=limit, min_temperature=min_temperature, agent_wide=agent_wide
        )

    def flush_all_pending_updates(self) -> int:
        """刷新所有待处理的更新（委托到 BufferModule）"""
        module = self._ensure_buffer_module()
        return module.flush()

    def _ensure_buffer_module(self):
        """懒加载 BufferModule（首次调用时初始化）"""
        if self._buffer_module is None:
            from neurova.cognitive_layers.memory_layer.modules.buffer_module import BufferModule

            self._buffer_module = BufferModule(buffer_size=100, flush_interval=30.0, auto_flush=False)
            self._buffer_module.init()
            logger.info("BufferModule lazily initialized")
        return self._buffer_module

    def compress_low_value_memories(
        self, dry_run: bool = True, limit: int = 500
    ) -> Dict[str, Any]:
        """对低重要性记忆执行相似压缩/合并（compression.* 配置组）

        候选：importance（0~100 归一化后）低于 compression.importance_threshold
        且未固化的记忆，最多 limit 条。MERGE 使用 MemoryCompressor 的语义压缩。

        Args:
            dry_run: True（默认）只返回合并计划，不修改任何数据
            limit: 候选上限，防全量遍历阻塞

        Returns:
            {dry_run, candidates, merged_count, groups, ...}
        """
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )
        from neurova.cognitive_layers.memory_layer.compression import (
            get_memory_compressor,
            CompressionStrategy,
        )
        from neurova.cognitive_layers.memory_layer.models import LifecycleStage

        cfg = get_memory_settings()
        imp_threshold = float(cfg.get("compression.importance_threshold", 0.3))
        sim_threshold = float(cfg.get("compression.similarity_threshold", 0.7))
        max_per_group = int(cfg.get("compression.max_memories_per_group", 10))
        window_hours = int(cfg.get("compression.time_window_hours", 24))
        enable_llm = bool(cfg.get("compression.enable_llm_compression", True))

        # 压缩是请求面操作：候选必须同 Agent、同属主且同聊天作用域，
        # 不能让房间上下文把 direct 记忆一起纳入，更不能跨用户改写。
        from neurova.collaboration.memory_scope import scope_from_metadata

        with self._lock:
            snapshot = [
                memory for memory in self._memories.values()
                if self.isOwnedByRequestScope(memory)
                and scope_from_metadata(memory.metadata) == self._eff_chat_scope()
            ]
        candidates = [
            m
            for m in snapshot
            if m.lifecycle_stage not in (LifecycleStage.FORGOTTEN, LifecycleStage.CRYSTALLIZED)
            and (float(m.importance) / 100.0) < imp_threshold
        ][:limit]

        if not candidates:
            return {
                "dry_run": dry_run,
                "candidates": 0,
                "merged_count": 0,
                "groups": [],
            }

        compressor = get_memory_compressor(
            llm_client=None,
            config={
                "similarity_threshold": sim_threshold,
                "max_memories_per_group": max_per_group,
                "time_window_hours": window_hours,
                "importance_threshold": imp_threshold,
                "enable_llm_compression": enable_llm,
            },
        )
        result = compressor.compress(
            [m.to_dict() for m in candidates],
            strategy=CompressionStrategy.SEMANTIC,
            threshold=sim_threshold,
            max_group_size=max_per_group,
        )

        report = {
            "dry_run": dry_run,
            "candidates": len(candidates),
            "merged_count": result.merged_count,
            "removed_count": result.removed_count,
            "groups": result.details.get("groups", []),
        }

        if dry_run:
            return report

        # 执行写回：keep 内容更新，组内其他成员软删（FORGOTTEN）
        with self._lock:
            for g in report["groups"]:
                keep_id = g.get("keep_id", "")
                keep = self._memories.get(keep_id)
                if keep is None or not self.isOwnedByRequestScope(keep):
                    continue
                if scope_from_metadata(keep.metadata) != self._eff_chat_scope():
                    continue
                merged_content = g.get("merged_content") or g.get("keep_content")
                if merged_content:
                    self._applyContentChange(keep, str(merged_content))
                for mid in g.get("member_ids", []):
                    if mid != keep_id and mid in self._memories:
                        self.forget(mid)

        return report

    def _ensure_forgetting_recovery_module(self):
        """懒加载 ForgettingRecoveryModule（首次调用时初始化）"""
        if self._forgetting_recovery_module is None:
            from neurova.cognitive_layers.memory_layer.modules.forgetting_recovery_module import (
                ForgettingRecoveryModule,
            )

            self._forgetting_recovery_module = ForgettingRecoveryModule(
                forgetting_rate=0.1, recovery_boost=0.5, min_retention=0.01
            )
            self._forgetting_recovery_module.init()
            logger.info("ForgettingRecoveryModule lazily initialized")
        return self._forgetting_recovery_module

    def archive_memory(self, memory_id: str) -> bool:
        """归档记忆

        BUG-6 修复: 加 _persist_memory 持久化 lifecycle_stage 变更。
        BUG-7 修复: 加 self._lock 保护读写路径。
        """
        with self._lock:
            mem = self._memories.get(memory_id)
            if mem:
                mem.lifecycle_stage = LifecycleStage.ARCHIVED
                # BUG-6 修复: 持久化 lifecycle_stage 变更
                self._persist_memory(mem)
                return True
            return False

    def delete_memory_soft(self, memory_id: str) -> bool:
        return self.forget(memory_id, soft=True)

    def _recover(self, memory_id: str, kind: str) -> bool:
        """恢复记忆的公共实现（kind: archive / soft_delete，用于恢复计数分账）。

        BUG-6 修复: 加 _persist_memory 持久化 lifecycle_stage 变更。
        BUG-7 修复: 加 self._lock 保护读写路径。
        """
        with self._lock:
            mem = self._memories.get(memory_id)
            if mem:
                mem.lifecycle_stage = LifecycleStage.ACTIVE
                # BUG-6 修复: 持久化 lifecycle_stage 变更
                self._persist_memory(mem)
                # 自 forgetting_recovery_storage_mixin 取长补短（2026-11-14 退役裁定）：
                # 恢复动作记账（进程内累计，不持久化），供 get_forgetting_statistics 的恢复率。
                counts = getattr(self, "_recovery_event_counts", None)
                if counts is None:
                    counts = self._recovery_event_counts = {"archive": 0, "soft_delete": 0}
                counts[kind] = counts.get(kind, 0) + 1
                return True
            return False

    def recover_from_archive(self, memory_id: str) -> bool:
        """从归档恢复记忆"""
        return self._recover(memory_id, "archive")

    def recover_from_delete(self, memory_id: str) -> bool:
        """从软删恢复记忆"""
        return self._recover(memory_id, "soft_delete")

    def get_archived_memories(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取已归档记忆

        BUG-7 修复: 加 self._lock 保护读路径。
        """
        with self._lock:
            return [m.to_dict() for m in self._memories.values() if m.lifecycle_stage == LifecycleStage.ARCHIVED][:limit]

    def get_deleted_memories(self, limit: int = 10) -> List[Dict[str, Any]]:
        """获取已删除记忆

        BUG-7 修复: 加 self._lock 保护读路径。
        """
        with self._lock:
            return [m.to_dict() for m in self._memories.values() if m.lifecycle_stage == LifecycleStage.FORGOTTEN][:limit]

    def cleanup_old_archived(self, days: int = 30) -> int:
        """清理归档超过 days 天的记忆（硬删，返回清理数）。

        自 forgetting_recovery_storage_mixin.cleanup_old_archives 取长补短
        （2026-11-14 退役裁定，见 docs/05-reports/全库代码审计报告_2026-11-14.md §5）：
        宿主以 lifecycle_stage 为单一事实源后，清理直接作用于 ARCHIVED 阶段记忆，
        按 updated_at 判旧；agent_wide=True 走管理页口径（清理是运维动作，不看请求作用域）。
        """
        cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        purged = 0
        with self._lock:
            stale = [
                memory_id
                for memory_id, mem in self._memories.items()
                if mem.lifecycle_stage == LifecycleStage.ARCHIVED and mem.updated_at < cutoff
            ]
            for memory_id in stale:
                if self.forget(memory_id, soft=False, agent_wide=True):
                    purged += 1
        if purged:
            logger.info("清理 %s 个超过 %s 天的归档记忆", purged, days)
        return purged

    def get_forgetting_statistics(self) -> Dict[str, Any]:
        """遗忘/恢复统计（自 forgetting_recovery_storage_mixin.get_forgetting_statistics
        取长补短，2026-11-14 退役裁定）。

        recovery 计数为进程内累计（见 _recover），不持久化；
        recovery_rate = 恢复次数 / (归档 + 遗忘 + 恢复)。
        """
        with self._lock:
            stage_distribution: Dict[str, int] = {}
            for mem in self._memories.values():
                key = mem.lifecycle_stage.value
                stage_distribution[key] = stage_distribution.get(key, 0) + 1
        counters = getattr(self, "_recovery_event_counts", {"archive": 0, "soft_delete": 0})
        recovered = counters.get("archive", 0) + counters.get("soft_delete", 0)
        archived = stage_distribution.get("archived", 0)
        forgotten = stage_distribution.get("forgotten", 0)
        denominator = archived + forgotten + recovered
        return {
            "stage_distribution": stage_distribution,
            "archived_count": archived,
            "forgotten_count": forgotten,
            "recovery_count": recovered,
            "recovery_from_archive": counters.get("archive", 0),
            "recovery_from_soft_delete": counters.get("soft_delete", 0),
            "recovery_rate": (recovered / denominator) if denominator else 0.0,
        }

    def get_recovery_history(self) -> List[Dict[str, Any]]:
        """获取恢复历史（委托到 ForgettingRecoveryModule，收集所有记忆的复习记录）

        Bug 10 修复: 原代码直接访问 module 私有字典的键集合,
        若 ForgettingRecoveryModule 实现变更会 AttributeError。现用 getattr 安全访问。
        """
        module = self._ensure_forgetting_recovery_module()
        # Bug 10 修复: 用 getattr 安全访问私有属性, 缺失时返回空 dict
        retention_map = getattr(module, "_retention", {}) or {}
        # 收集所有已注册记忆的复习历史，转换为 dict 列表
        history: List[Dict[str, Any]] = []
        for memory_id in list(retention_map.keys()):
            review_timestamps = module.get_review_history(memory_id)
            if review_timestamps:
                history.append(
                    {
                        "memory_id": memory_id,
                        "review_count": len(review_timestamps),
                        "last_review": review_timestamps[-1] if review_timestamps else None,
                        "retention": module.get_retention(memory_id),
                    }
                )
        return history

    def permanently_delete_memory(self, memory_id: str) -> bool:
        return self.forget(memory_id, soft=False)

    def forget(self, memory_id: str, soft: bool = True, agent_wide: bool = False) -> bool:
        """遗忘记忆"""
        # Bug 5 修复：加 RLock 保护，避免并发 forget 同一 memory_id 抛 KeyError
        with self._lock:
            if memory_id not in self._memories:
                return False
            mem = self._memories[memory_id]
            # 审计修复 (P1-6): 校验记忆归属 —— 知道对方 memory_id 不能越权删除;
            # agent_wide=True(管理页口径)仅校验 agent 归属。
            if not self.isOwnedByRequestScope(mem, agent_wide):
                logger.warning(
                    "拒绝越权删除记忆: id=%s 归属(%s,%s,%s) 请求作用域(%s,%s,%s) agent_wide=%s",
                    memory_id, mem.agent_id, mem.neuser_id, mem.user_id,
                    self._agent_id, self._eff_neuser_id(), self._eff_user_id(),
                    agent_wide,
                )
                return False
            if soft:
                self._memories[memory_id].lifecycle_stage = LifecycleStage.FORGOTTEN
                self._persist_memory(self._memories[memory_id])  # 更新持久化
            else:
                del self._memories[memory_id]
                # 审计 P1-D6：关键词倒排增量摘除（与撤销共用同一处收口）
                self._drop_from_recall_indexes(memory_id)
                # 删除按**行自带三元组**算：`agent_wide=True` 是管理页口径，本来就要能删
                # 他人作用域的行；按调用现场的三元组删，跨作用域那一行会"内存删了、盘上留着"，
                # 重启即复活（§6-227 同根因的第三击）。
                self._delete_persisted_memory(
                    memory_id, owner=(mem.agent_id, mem.neuser_id, mem.user_id)
                )  # 删除持久化
                # D5 接线：硬删同步摘除情感传导图节点与关联（软删保留情感态）
                conduction = getattr(self, "_emotion_conduction", None)
                if conduction is not None:
                    conduction.remove_memory(memory_id)
                # 记忆 ↔ 媒体资产关系随硬删清理（软删保留引用，召回排除即可）
                try:
                    from neurova.core.memory_media_links import unlinkMemory

                    unlinkMemory(memory_id, agent_id=mem.agent_id)
                except Exception as e:  # noqa: BLE001 - 关系清理失败留告警，不阻断删除
                    logger.warning("记忆媒体关系清理失败 memory=%s: %s", memory_id, e)
            self._stats["total_memories"] = len(self._memories)
        # 事件投递在锁外执行，避免持锁调用 handler 导致递归死锁
        self._publishMemoryEvent(
            MemoryEventName.MEMORY_DELETED,
            {"memory_id": memory_id, "soft": soft},
        )
        # HS-07：删除/软删源记忆 → 同作用域依赖产物新鲜度级联（只标不物理删）
        try:
            from neurova.cognitive_layers.memory_layer.freshness import (
                freshnessScopeOfMemory,
                markFreshnessForRemovedSource,
            )

            markFreshnessForRemovedSource(
                self, memory_id,
                scope=freshnessScopeOfMemory(self, mem),
                reason="sourceRemoved",
            )
        except Exception:  # noqa: BLE001 - 新鲜度级联失败不阻断删除
            logger.warning("记忆新鲜度级联失败（删除不阻断）: %s", memory_id, exc_info=True)
        return True

    def close(self) -> None:
        """优雅关闭：停标志 + 关闭常驻 WAL 连接。

        B-1 轮实证（2026-09-11）：3820cdd9 引入 _persist_conn 常驻连接时漏修
        本生命周期——不关则 agent 工作区删除/包导入回滚 rmtree 撞
        neurova_memories_persist.db 句柄（Windows WinError 32）。
        """
        self._started = False
        # D5 接线：情感传导快照随关闭落盘
        try:
            self.flush_emotion_conduction()
        except Exception as e:  # noqa: BLE001 — 收尾不外泄
            logger.warning("emotion conduction flush failed: %s", e)
        conn = getattr(self, "_persist_conn", None)
        if conn is not None:
            with self._persist_db_lock:
                try:
                    conn.close()
                except Exception as e:  # noqa: BLE001 — 收尾不外泄
                    logger.warning("persist conn close failed: %s", e)
                self._persist_conn = None
        logger.info("MemoryManager closed: agent_id=%s", self._agent_id)
