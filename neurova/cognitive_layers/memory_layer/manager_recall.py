"""MemoryManager 语义召回、向量索引与记忆查询读面。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Dict, List, Optional

from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName
from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol
from neurova.cognitive_layers.memory_layer.models import (
    LifecycleStage,
    Memory,
    MemoryCategory,
    MemoryOrigin,
    MemoryType,
)
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ['MemoryRecallMixin', 'sqlite3']


def _is_valid_category(category: str) -> bool:
    """判断字符串是否是合法 MemoryCategory 枚举值"""
    try:
        MemoryCategory(category)
        return True
    except (ValueError, KeyError):
        return False


def _filter_by_category(mems: List[Memory], category: str) -> List[Memory]:
    """按 category 过滤记忆列表

    支持两种模式：
    1. 合法 MemoryCategory 枚举值（如 'general'/'conversation'） → 按 m.category.value 精确匹配
    2. 任意字符串（测试或自定义标签）→ 按 metadata._original_category 匹配
       （remember 时若 category 非法枚举，会 fallback 到 GENERAL 但在 metadata 中保留原始字符串）
    """
    if resolveManagerSymbol(globals(), "_is_valid_category")(category):
        return [m for m in mems if m.category.value == category]
    # 非法枚举字符串：按 remember 时保留的 metadata._original_category 匹配
    return [m for m in mems if m.metadata.get("_original_category") == category]


class MemoryRecallMixin:
    def recall(
        self,
        query: str = "",
        category: Optional[str] = None,
        limit: int = 10,
        min_temperature: float = 0.0,
        agent_wide: bool = False,
        memory_type: Optional[str] = None,
        **kwargs,
    ) -> List[Dict[str, Any]]:
        """检索记忆

        支持两种检索模式：
        1. 语义搜索（默认）：使用语义相似度匹配
        2. 关键词搜索：使用子字符串匹配（兼容旧版）

        P-3 修复:
          - 排除 lifecycle_stage == FORGOTTEN 的记忆（forget 后不应再被 recall 返回）
          - category 支持任意字符串（非法枚举值按 metadata._original_category 匹配）

        agent_wide=True: 管理/浏览口径, 基集改为 agent 全量(仅 agent_id 过滤);
        默认 False: 聊天检索, 保持生效三元组(`_scoped_memories`)三层隔离。

        memory_type: 按记忆类型过滤（semantic/episodic/procedural/pattern/
        emotional/working，管理页类型页签契约，2026-09-08）；非法值静默不匹配。
        """
        import time as _time

        _opStart = _time.perf_counter()
        with self._lock:
            # M-06: 基集构造必须在锁内完成——_scoped_memories/_agent_memories 迭代
            # self._memories.values()，锁外调用会与 remember/forget 的字典增删竞态，
            # 触发 RuntimeError: dictionary changed size during iteration
            base = self._agent_memories() if agent_wide else self._scoped_memories()
            self._stats["recall_count"] += 1
            # 审计修复: 检索路径统一按生效三元组过滤 (agent_wide 时基集已
            # 按 agent 口径扩权, 此处不再重复收窄)
            results = base
            if not agent_wide:
                results = [m for m in results if self._isChatScopeVisible(m)]

            # P-3 修复: 排除已遗忘记忆（forget soft-delete 后不应被 recall 返回）
            results = [m for m in results if m.lifecycle_stage != LifecycleStage.FORGOTTEN]

            # C6：fact 级有效期——生效窗口外的记忆不进召回（谓词单点
            # Memory.isVisibleAt；NULL 窗口行为不变）
            results = [m for m in results if m.isVisibleAt()]

            # 按类型过滤（页签契约，2026-09-08）：逗号分隔多值——长期记忆页签
            # 传 "semantic,episodic,procedural,pattern,emotional"（排除 working）。
            # 合法值并入过滤集；非法值忽略并告警；全部非法 → 确定性空结果
            # （显式过滤不静默回退全量）。
            if memory_type:
                wanted_types = set()
                for _token in str(memory_type).split(","):
                    _token = _token.strip()
                    if not _token:
                        continue
                    try:
                        wanted_types.add(MemoryType(_token))
                    except (ValueError, KeyError):
                        logger.warning("recall 收到非法 memory_type '%s'，忽略该值", _token)
                if wanted_types:
                    results = [m for m in results if m.memory_type in wanted_types]
                else:
                    results = []

            # 按分类过滤（支持合法枚举值 + 任意字符串标签）
            if category:
                results = resolveManagerSymbol(globals(), "_filter_by_category")(results, category)

            # 按温度过滤
            if min_temperature > 0:
                results = [m for m in results if m.temperature >= min_temperature]

            # 检索模式
            use_semantic = kwargs.get("use_semantic", True)
            # HS-12：解析可选 query_date 与查询时间窗（单源 temporal_query_parser）
            from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
                dateBoostEnabled,
                parse_relative_time_window,
                parseQueryDate,
            )

            parsed_query_date = parseQueryDate(kwargs.get("query_date"))
            parsed_window = (
                parse_relative_time_window(query, now=parsed_query_date)
                if query else None
            )

            if query:
                if use_semantic:
                    # 语义搜索模式
                    # agent_wide 透传（防回归 2026-09-09）：管理口径检索基集是
                    # agent 全量，_semantic_recall 内不得再按请求作用域三元组
                    # 收窄，否则登录用户（'1','1'）搜不到 default 三元组存量
                    # 记忆（列表可见、搜索不可见的割裂根因）。
                    results = self._semantic_recall(
                        query, results, limit, agent_wide=agent_wide,
                        time_window=parsed_window, query_date=parsed_query_date,
                    )
                else:
                    # 兼容旧版：简单关键词匹配
                    query_lower = query.lower()
                    results = [m for m in results if query_lower in m.content.lower()]
                    if results and (parsed_window is not None or parsed_query_date is not None) and dateBoostEnabled():
                        from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
                            computeDateBoostMultiplier,
                        )

                        results.sort(
                            key=lambda m: (
                                m.temperature
                                * computeDateBoostMultiplier(
                                    m, time_window=parsed_window, query_date=parsed_query_date,
                                )[0]
                            ),
                            reverse=True,
                        )

            # 按温度排序（如果没有语义分数）。S16：promoted/contested 纪律状态
            # 以有界乘性权重进入排序（默认开启后不再是只写不读的 metadata）。
            if not use_semantic or not query:
                from neurova.memory_discipline import (
                    disciplineRecallMultiplier,
                    memoryDisciplineEnabled,
                )

                if memoryDisciplineEnabled():
                    results.sort(
                        key=lambda m: m.temperature
                        * disciplineRecallMultiplier(m.metadata),
                        reverse=True,
                    )
                else:
                    results.sort(key=lambda m: m.temperature, reverse=True)

            # 审计 P1-D2：touch 后的温度/访问计数更新批量落盘（单事务
            # executemany），替代逐条 connect+commit（top-10 即 10 次 fsync）
            # 评测只读模式（hit_writeback=False）跳过：ranking 评测不得改库，
            # 也不发命中事件——EventBus 异步消费者（情绪/线索模块）会在查询
            # 并发期改状态/写库，线程调度竞争让读数随跑漂移（E1 实测 3/8）。
            touched = results[:limit]
            if touched and getattr(self, "_hit_writeback", True):
                for m in touched:
                    m.touch()
                # 审计 P1-D2：批量落盘；单条场景仍走 _persist_memory（保留
                # 子类/Spy 对持久化的可观察钩子——Bug6 测试契约）
                if len(touched) == 1:
                    self._persist_memory(touched[0])
                else:
                    self.persist_memory_batch(touched)
                for m in touched:
                    self._publishMemoryEvent(
                        MemoryEventName.MEMORY_ACCESSED,
                        {"memory_id": m.id, "temperature": m.temperature},
                    )

            resultDicts = [m.to_dict() for m in results[:limit]]
            # HS-21：注入特征检测——命中标 injectionRisk 并降权/拒答（无命中零变化）
            from neurova.cognitive_layers.memory_layer.injection_guard import (
                injectionGuardEnabled,
                applyInjectionGuardToDictResults,
            )

            injectionTrace = None
            if injectionGuardEnabled():
                resultDicts, injectionTrace = applyInjectionGuardToDictResults(
                    resultDicts, source="manager_recall",
                    scope=(
                        getattr(self, "_agent_id", "default"),
                        self._eff_neuser_id(), self._eff_user_id(), self._eff_chat_scope(),
                    ),
                )
            if getattr(self, "_hit_writeback", True):
                from neurova.cognitive_layers.memory_layer.memory_operation_log import (
                    OPERATION_RECALL,
                    OUTCOME_OK,
                    recordMemoryOperation,
                )

                recordMemoryOperation(
                    OPERATION_RECALL, OUTCOME_OK, reason=f"results={len(resultDicts)}",
                    durationMs=(_time.perf_counter() - _opStart) * 1000.0,
                    scope=(
                        getattr(self, "_agent_id", "default"),
                        self._eff_neuser_id(), self._eff_user_id(), self._eff_chat_scope(),
                    ),
                )
            if injectionTrace is not None and injectionTrace.get("flagged"):
                for item in resultDicts:
                    if item.get("injectionRisk"):
                        meta = item.get("metadata")
                        if not isinstance(meta, dict):
                            meta = {}
                            item["metadata"] = meta
                        meta["injectionGuardTrace"] = injectionTrace
            return resultDicts

    def _get_vector_store(self):
        """P2-1 真向量召回：按隔离键缓存的 UnifiedVectorStore（faiss/fastembed/ONNX/TF-IDF 链）。

        每个隔离三元组独立分库——增量索引只含本作用域记忆，天然满足
        跨用户隔离（search 只见本 store 内容）。
        """
        key = (self._agent_id, self._eff_neuser_id(), self._eff_user_id(), self._eff_chat_scope())
        if not hasattr(self, "_vector_stores"):
            self._vector_stores = {}
        store = self._vector_stores.get(key)
        if store is None:
            from neurova.cognitive_layers.memory_layer.unified_vector_store import UnifiedVectorStore

            store = UnifiedVectorStore(backend="auto")
            self._vector_stores[key] = store
            # 资源修复: 每隔离三元组一个全量向量库, 此前只增不减;
            # 超过 20 个作用域时按插入序淘汰最老(下次访问重建)
            while len(self._vector_stores) > 20:
                self._vector_stores.pop(next(iter(self._vector_stores)), None)
        return store

    def register_runtime_vector_store(self, store) -> None:
        """登记一个需要在运行期增量维护的向量库（由 MemCore 装配 MoE 时调用）。

        MoE 路由器持有的是 init_moe_router 自建的 UnifiedVectorStore，与本类
        按隔离键缓存的召回 store 不是同一对象；此前它只在启动扫描时被灌满，
        运行期新增/遗忘的记忆要到下次重启才进得了 MoE 检索。

        只同步"新增"与"硬删除"，与既有语义索引钩子同处、同语义：
        index_memories(incremental=True) 按 id 去重跳过（不更新既有 id 的内容），
        软遗忘（lifecycle_stage=FORGOTTEN）也不摘除——启动扫描按该谓词过滤。
        """
        self._runtime_vector_store = store

    def _sync_runtime_vector_store(self, mem: "Memory" = None, memory_id: str = "") -> None:
        """把单条记忆的写入/删除镜像到运行期向量库（未登记则直接返回）"""
        store = self._runtime_vector_store
        if store is None:
            return
        try:
            if memory_id:
                store.remove_documents(lambda indexed_id: indexed_id == memory_id)
            else:
                store.index_memories([mem.to_dict()], incremental=True)
        except Exception as e:
            logger.warning("运行期向量库同步失败: %s", e)

    def _semantic_recall(
        self,
        query: str,
        memories: list,
        limit: int,
        agent_wide: bool = False,
        time_window=None,
        query_date=None,
    ) -> list:
        """语义搜索检索（P2-1 真向量混合召回）。

        历史：
        - BUG-2 修复: 关键词索引每次重建（O(n) per query）
        - Bug 8/审计修复: 入口三元组过滤防跨用户泄漏

        P2-1 语义升级（评测"假向量"清零）：
        1. 向量路径：UnifiedVectorStore 增量索引（同 id 去重，仅新记忆编码）
           + 向量相似度搜索——真语义召回，非子串匹配
        2. 关键词路径：保留原 semantic_search 链路兜底
        3. RRF 融合两路结果（向量权重 0.7 / 关键词 0.3）
        4. 向量库不可用 → 整体降级关键词路径（行为与历史一致）

        隔离：每隔离三元组独立分库 + 入口三元组过滤双保险。
        agent_wide=True（管理页/记忆 API 浏览口径）时跳过三元组收窄，
        与 get_memory(agent_wide=True) 的既有先例同规则——只校验 agent 归属。
        """
        # 隔离过滤（保留：双保险的第 2 层；agent_wide 管理口径豁免）
        memories = [m for m in memories if self.isOwnedByRequestScope(m, agent_wide)]
        if not memories:
            return []

        id_to_memory = {m.id: m for m in memories}

        # 1) 向量路径：仅对新增 id 增量索引（无新增不调用/不复制全量记忆）
        vector_hits: List[tuple] = []  # [(memory_id, rank)]
        try:
            store = self._get_vector_store()
            indexed_ids = getattr(store, "memory_ids", None)
            if isinstance(indexed_ids, (list, tuple, set)):
                known = set(indexed_ids)
                new_memories = [m for m in memories if m.id not in known]
                if new_memories or not known:
                    store.index_memories(
                        [m.to_dict() for m in new_memories], incremental=True
                    )
            else:
                store.index_memories([m.to_dict() for m in memories], incremental=True)
            hits = store.search(query, limit=limit * 2)
            vector_hits = [
                (rank, h.get("id")) for rank, h in enumerate(hits)
                if h.get("id") and float(h.get("score", 0.0) or 0.0) > 0
            ]
        except Exception as e:
            logger.warning("向量召回失败，降级关键词路径: %s", e)
            vector_hits = []

        # 2) 关键词路径（保留原链路兜底）
        keyword_hits: List[tuple] = []
        try:
            from neurova.cognitive_layers.memory_layer.semantic_search import get_semantic_search

            search = get_semantic_search()
            # 审计 P1-D6：不再每查询 clear+全量重建（O(N)@锁内）。首次建
            # 全量；此后增量由 remember/delete 钩子 upsert/remove 维护。
            if not search._keyword_index:
                search.build_keyword_index(
                    [m.to_dict() for m in memories], self.associationCueTexts()
                )
            # search_by_keywords 返回 List[str]（memory id 列表），非元组
            _kw_ids = search.search_by_keywords(query, limit=limit * 2)
            keyword_hits = list(enumerate(_kw_ids))  # (rank, memory_id)
        except Exception as e:
            logger.debug("关键词搜索模块不可用，退化为子串匹配: %s", e)
            query_lower = query.lower()
            # 必须与主路径的 (rank, id) 顺序保持一致，否则下游
            # `for rank, mid in keyword_hits` 解包后 mid 变成 int，
            # id_to_memory[mid] 全部 miss，降级路径恒定返回空结果。
            keyword_hits = [
                (rank, m.id)
                for rank, m in enumerate(memories)
                if query_lower in m.content.lower()
            ]

        # 3) RRF 融合（向量 0.7 / 关键词 0.3）
        # P1-9: 融合分乘 origin 信任权重——untrusted（外部网络抓取）降权，
        # 其余来源不衰减；读取在锁外已完成的 id_to_memory 映射。
        origin_weights = MemoryOrigin.weights()
        fused: Dict[str, float] = {}
        for rank, mid in vector_hits:
            fused[mid] = fused.get(mid, 0.0) + 0.7 / (60 + rank + 1)
        for rank, mid in keyword_hits:
            fused[mid] = fused.get(mid, 0.0) + 0.3 / (60 + rank + 1)

        # 3b) 联想线索的向量通道（批 C-1）：**只加分不重排**，也不自己出结果。
        #     命中 id 必须先落在生效作用域的基集里——这是跨用户串味道的第二道门
        #     （取行已按三元组筛过，这里再对齐基集，防通道索引陈旧于作用域切换）。
        if self._cueChannel is not None:
            try:
                from neurova.cognitive_layers.memory_layer.association_cue_index import (
                    cueScoreContribution,
                )

                primaryTop = max(fused.values(), default=0.0)
                cueCeiling = primaryTop * (1.0 - 1e-9)
                for memoryId, cueRank, _cosine in self._cueChannel.recall(
                    self._embeddingForNewRow(query), limit=max(limit, 10)
                ):
                    if memoryId in id_to_memory:
                        base = fused.get(memoryId, 0.0)
                        boosted = base + cueScoreContribution(cueRank)
                        if primaryTop > 0.0:
                            # 线索只补充可达性：可把候选顶进前五，但不得压过主两路的
                            # 头名（TM-1 描述性 top-1 地板；只加分不减分须真成立）。
                            boosted = min(boosted, cueCeiling)
                        fused[memoryId] = max(base, boosted)
            except Exception as e:  # noqa: BLE001 - 通道点火失败退化为原有两路，不吞主链路
                logger.debug("联想线索通道点火失败（退化为原有两路）: %s", e)

        from neurova.memory_discipline import (
            disciplineRecallMultiplier,
            memoryDisciplineEnabled,
        )
        from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
            computeDateBoostMultiplier,
            dateBoostEnabled,
        )

        # HS-12：若调用方传入 query_date 但 query 本身带相对时间词，则在同源解析一次时间窗
        effective_window = time_window
        if effective_window is None and query_date is not None:
            from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
                parse_relative_time_window,
            )

            effective_window = parse_relative_time_window(query, now=query_date)
        apply_date_boost = (
            (effective_window is not None or query_date is not None)
            and dateBoostEnabled()
        )

        for mid in fused:
            mem_obj = id_to_memory.get(mid)
            if mem_obj is not None:
                fused[mid] *= origin_weights.get(mem_obj.origin, 1.0)
                if memoryDisciplineEnabled():
                    fused[mid] *= disciplineRecallMultiplier(mem_obj.metadata)
                if apply_date_boost:
                    fused[mid] *= computeDateBoostMultiplier(
                        mem_obj, time_window=effective_window, query_date=query_date,
                    )[0]

        ordered_ids = [mid for mid, _ in sorted(fused.items(), key=lambda kv: -kv[1])]
        return [id_to_memory[mid] for mid in ordered_ids if mid in id_to_memory][:limit]

    def get_memory(self, memory_id: str, agent_wide: bool = False) -> Optional[Dict[str, Any]]:
        """获取单条记忆

        BUG-7 修复: 加 self._lock 保护, 避免并发 forget 时 RuntimeError。
        agent_wide=True: 管理页口径, 仅校验 agent 归属。
        """
        with self._lock:
            mem = self._memories.get(memory_id)
            # 审计修复 (P1-6): 与 forget 同规则 —— 不属于当前作用域的记忆视同不存在
            # （三元组比较只在 isOwnedByRequestScope 一处，列表面的 owned 同源）
            if mem and not self.isOwnedByRequestScope(mem, agent_wide):
                mem = None
            if mem:
                mem.touch()
                self._publishMemoryEvent(
                    MemoryEventName.MEMORY_ACCESSED,
                    {"memory_id": mem.id},
                )
                return mem.to_dict()
            return None

    def search_memories(self, query: str, limit: int = 10) -> List[Dict[str, Any]]:
        """搜索记忆（recall 别名）"""
        return self.recall(query=query, limit=limit)

    def get_memories(
        self,
        category: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
        agent_wide: bool = False,
    ) -> List[Dict[str, Any]]:
        """获取记忆列表（可按 category 过滤）

        Args:
            category: 可选分类过滤。支持两种模式：
                      (1) 合法 MemoryCategory 枚举值 → 按 m.category.value 匹配
                      (2) 任意字符串 → 按 metadata._original_category 匹配（remember 时保留）
            limit: 返回上限
            offset: 偏移量
            agent_wide: True=agent 级浏览口径(管理页), False=生效三元组(默认)
        """
        with self._lock:
            # M-06: 基集构造移入锁内（同 recall 修复）
            base = self._agent_memories() if agent_wide else self._scoped_memories()
            # 审计修复: 读路径默认按生效三元组过滤; agent_wide 基集已按 agent 口径扩权
            mems = base

            # 排除已遗忘记忆（forget 后不应被 get_memories 返回）
            mems = [m for m in mems if m.lifecycle_stage != LifecycleStage.FORGOTTEN]

            # 按分类过滤
            if category:
                mems = resolveManagerSymbol(globals(), "_filter_by_category")(mems, category)

            mems.sort(key=lambda m: m.created_at, reverse=True)
            return [m.to_dict() for m in mems[offset : offset + limit]]

    def scopedMemoryObjects(self) -> List:
        """作用域内的 Memory 对象枚举（T2 temporal 通道读面）。

        与 get_all_memories（dict 投影）不同：这里返回 Memory 对象本体，
        供需要**行级谓词**（occurredWithin/isVisibleAt 单点）的读方使用，
        避免谓词在 dict 层抄第二份。作用域仲裁走唯一仲裁器 isOwnedByRequestScope。
        """
        with self._lock:
            return [
                mem
                for mem in self._memories.values()
                if self.isOwnedByRequestScope(mem)
                and self._isChatScopeVisible(mem)
            ]

    def get_top_memories_by_temperature(self, limit: int = 10) -> List[Dict[str, Any]]:
        """温度 Top-N（审计 P1-D7：SQL ORDER BY temperature DESC LIMIT n 走
        idx_mem_temperature 索引，替代全量 get_all_memories 深拷贝 + O(N log N)
        排序——温度通道每查询全库扫描的根因）。

        P1-14（审计 2026-11-16）：SQL 生产侧补**生效三元组**过滤（含共享行候选，
        与 `searchMemoriesFulltext` 同一谓词形状）＋排除 `forgotten`——此前无作用域
        条件，同 agent 库内任意登录用户可检索他人高温记忆原文。取出后仍经
        `isOwnedByRequestScope`（三层隔离唯一仲裁器）逐行仲裁，SQL 候选与仲裁
        不会各松各的。
        """
        if not getattr(self, "_persist_db_path", None):
            return []
        conn = None
        released = False
        try:
            conn = getattr(self, "_persist_conn", None)
            if conn is None:
                # 兜底短连接走池（ADR 0014）；常驻连接在场时不得归还
                from neurova.core.database import get_short_connection

                conn = get_short_connection(self._persist_db_path)
                released = True
            conn.row_factory = resolveManagerSymbol(globals(), "sqlite3").Row
            scope = (self._agent_id, self._eff_neuser_id(), self._eff_user_id())
            rows = conn.execute(
                "SELECT * FROM memories"
                " WHERE ((agent_id = ? AND neuser_id = ? AND user_id = ?)"
                " OR shared = 1 OR share_group_ids != '[]')"
                " AND lifecycle_stage != 'forgotten'"
                " ORDER BY temperature DESC, id ASC LIMIT ?",
                (*scope, int(limit)),
            ).fetchall()
            results = []
            for row in rows:
                try:
                    mem = self._row_to_memory(row)
                    # 唯一仲裁器裁决：本作用域行放行，共享行按组交集放行
                    if not self.isOwnedByRequestScope(mem):
                        continue
                    if not self._isChatScopeVisible(mem):
                        continue
                    results.append(
                        {
                            # M-25: 作用域限定行 id 剥前缀, 不向消费方泄漏
                            "id": mem.id,
                            # U2 读侧透明解密：温度通道自拼 dict，与 to_dict 同一
                            # 出口解密（neurova_recall 温度通道消费本面）。
                            "content": mem.plaintextContent(),
                            "temperature": row["temperature"],
                            "category": row["category"],
                            "lifecycle_stage": row["lifecycle_stage"],
                            "metadata": json.loads(row["metadata"] or "{}"),
                        }
                    )
                except Exception:  # noqa: BLE001 - 单行损坏跳过
                    continue
            return results
        except Exception as e:
            logger.warning("get_top_memories_by_temperature failed: %s", e)
            return []
        finally:
            if released and conn is not None:
                from neurova.core.database import release_short_connection

                release_short_connection(conn)

    def get_all_memories(self, scoped: bool = False) -> List[Dict[str, Any]]:
        """获取记忆列表。

        Args:
            scoped: True＝**请求面**（召回通道等），按当前请求作用域过滤——
                只回第 2/3 层（neuser/user）与生效作用域一致的行（P1-10 票 A；
                跨人串忆的堵点就在这里）；False＝**系统面**（睡眠整合、关机
                持久化、MoE 建索引等后台任务），全量，不受请求作用域约束。
        """
        with self._lock:
            if not scoped:
                return [m.to_dict() for m in self._memories.values()]
            neuser, user = self._eff_neuser_id(), self._eff_user_id()
            return [
                m.to_dict()
                for m in self._memories.values()
                if getattr(m, "neuser_id", None) == neuser
                and getattr(m, "user_id", None) == user
                and self._isChatScopeVisible(m)
            ]

    def get_average_temperature(self) -> float:
        """获取全库平均记忆温度（供睡眠阶段判定等使用；空库返回 0.0）"""
        with self._lock:
            if not self._memories:
                return 0.0
            return sum(m.temperature for m in self._memories.values()) / len(self._memories)

    def get_memory_count(self) -> int:
        """获取当前记忆总数（轻量 O(1)，供认知负荷评估等使用）"""
        with self._lock:
            return len(self._memories)

    def query_memories(self, **filters) -> List[Dict[str, Any]]:
        """查询记忆（高级过滤）"""
        return self.recall(
            query=filters.get("query", ""),
            category=filters.get("category"),
            limit=filters.get("limit", 10),
        )

    def recall_with_trace(self, query: str, **kwargs) -> List[Dict[str, Any]]:
        return self.recall(query, **kwargs)
