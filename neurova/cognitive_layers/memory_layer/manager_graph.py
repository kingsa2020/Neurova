"""MemoryManager 冲突、关系、图遍历与可解释性工具族。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["MemoryGraphMixin"]


class MemoryGraphMixin:
    def _conflictReading(self) -> Dict[str, Any]:
        """冲突账读数（/memory/stats 与 get_conflict_summary 同源）。"""
        module = self._conflict_module
        if module is None:
            return {"total": 0, "resolved": 0, "unresolved": 0, "by_type": {}}
        stats = module.get_stats()
        return {
            "total": stats.get("total_conflicts", 0),
            "resolved": stats.get("resolved", 0),
            "unresolved": stats.get("unresolved", 0),
            "by_type": dict(stats.get("by_type", {})),
        }


    def _ensure_conflict_module(self):
        """懒加载 ConflictModule（首次调用时初始化）"""
        if self._conflict_module is None:
            from neurova.cognitive_layers.memory_layer.modules.conflict_module import ConflictModule

            self._conflict_module = ConflictModule(auto_resolve=False)
            self._conflict_module.init()
            logger.info("ConflictModule lazily initialized")
        return self._conflict_module


    def _ensure_relation_module(self):
        """懒加载 RelationModule（首次调用时初始化）"""
        if self._relation_module is None:
            from neurova.cognitive_layers.memory_layer.modules.relation_module import RelationModule

            self._relation_module = RelationModule()
            self._relation_module.init()
            logger.info("RelationModule lazily initialized")
        return self._relation_module


    def get_traces_by_trigger(
        self, trigger: Optional[str] = None, limit: int = 10, **kwargs
    ) -> List[Dict[str, Any]]:
        """按来源获取冲突账（P-1 修复: 接受 trigger 位置参数 + limit）。

        `trigger` 此前**无任何过滤效果**（注释自陈"返回全部"）——按来源取账是
        冲突账唯一的读取口径（谁检出的、哪条链检出的），故把它接到
        `ConflictModule.record(source=...)` 写下的 `source` 上。
        """
        module = self._ensure_conflict_module()
        conflicts = module.get_conflicts(source=trigger or None)
        traces = [c.to_dict() for c in conflicts]
        return traces[:limit]


    def record_conflicts(self, conflicts: List[Dict[str, Any]], *, source: str = "") -> int:
        """把检测到的冲突落进记忆侧的账，返回真正入账的条数。

        检测链（`post_chat_pipeline._step_conflict_detection`）的写入收口：
        检出多少不等于账上留下多少——依据缺失的按 `ConflictModule.record` 的
        诚实边界拒绝入账，这里的返回值如实反映差额。
        """
        from neurova.cognitive_layers.memory_layer.modules.conflict_module import (
            ConflictType,
        )

        # 只认唯一判据产出的类型：来源不明的载荷不入账（宁可不记，
        # 也不记一条自己都说不清属于哪类的账）。v2 退役时并入的同属性异值判据
        # 产出 `attribute_conflict`，必须在这里同步认领，否则检出会被静默吞成 0。
        _knownKinds = {"negation_conflict", "semantic_contradiction", "attribute_conflict"}
        module = self._ensure_conflict_module()
        recorded = 0
        for item in conflicts or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "") not in _knownKinds:
                continue
            basis = str(item.get("basis") or item.get("description") or "").strip()
            if not basis:
                continue
            kind = ConflictType.CONTRADICTION
            stored = module.record(
                str(item.get("memory1_id") or ""),
                str(item.get("memory2_id") or ""),
                kind,
                basis,
                confidence=float(item.get("contradiction_score") or 0.0) or 0.7,
                source=source,
            )
            if stored is not None:
                recorded += 1
        return recorded


    def detect_conflict(self, **kwargs) -> List[Dict[str, Any]]:
        """检测冲突（委托到 ConflictModule.detect_conflict）"""
        module = self._ensure_conflict_module()
        conflict = module.detect_conflict(
            memory_id_1=kwargs.get("memory_id_1", ""),
            content_1=kwargs.get("content_1", ""),
            memory_id_2=kwargs.get("memory_id_2", ""),
            content_2=kwargs.get("content_2", ""),
        )
        return [conflict.to_dict()] if conflict else []


    def detect_time_conflicts(self, **kwargs) -> List[Dict[str, Any]]:
        """检测时间冲突（委托到 ConflictModule.get_conflicts，无时间过滤）"""
        module = self._ensure_conflict_module()
        conflicts = module.get_conflicts()
        return [c.to_dict() for c in conflicts]


    def detect_all_conflicts(self) -> List[Dict[str, Any]]:
        """检测所有冲突（委托到 ConflictModule.get_conflicts）"""
        module = self._ensure_conflict_module()
        conflicts = module.get_conflicts()
        return [c.to_dict() for c in conflicts]


    def get_conflict_summary(self) -> Dict[str, Any]:
        """获取冲突摘要（委托到 ConflictModule.get_stats）"""
        module = self._ensure_conflict_module()
        return module.get_stats()


    def add_relation(self, **kwargs) -> bool:
        """添加关系（委托到 RelationModule.add_relation）"""
        module = self._ensure_relation_module()
        from neurova.cognitive_layers.memory_layer.modules.relation_module import RelationType
        relation_type_str = kwargs.get("relation_type", "association")
        try:
            relation_type = RelationType(relation_type_str)
        except ValueError:
            relation_type = RelationType.ASSOCIATION
        module.add_relation(
            source_id=kwargs.get("source_id", ""),
            target_id=kwargs.get("target_id", ""),
            relation_type=relation_type,
            strength=kwargs.get("strength", 0.5),
            metadata=kwargs.get("metadata"),
        )
        # D5 接线：关系面作为情感传导关联图的数据源之一（自动回流成边）
        try:
            self._ensure_emotion_conduction().add_association(
                kwargs.get("source_id", ""), kwargs.get("target_id", "")
            )
        except Exception:  # noqa: BLE001 - 观测副路径失败不影响关系写入
            logger.debug("情感传导关联回流跳过", exc_info=True)
        # 关系写入口必须让懒建图失效：否则 traverse/analyze 永远读首次快照。
        self._graph_traversal = None
        return True


    def get_relations(self, **kwargs) -> List[Dict[str, Any]]:
        """获取关系（委托到 RelationModule.get_all_relations）"""
        module = self._ensure_relation_module()
        memory_id = kwargs.get("memory_id", "")
        relations = module.get_all_relations(memory_id)
        return [r.to_dict() for r in relations]


    def delete_relation(self, **kwargs) -> bool:
        """删除关系（委托到 RelationModule.remove_relation）"""
        module = self._ensure_relation_module()
        relation_id = kwargs.get("relation_id", "")
        removed = module.remove_relation(relation_id)
        if removed:
            self._graph_traversal = None
        return removed


    def get_memory_graph(self, **kwargs) -> Dict[str, Any]:
        """获取记忆图谱（委托到 RelationModule.get_stats）"""
        module = self._ensure_relation_module()
        return module.get_stats()


    def _ensure_graph_traversal(self):
        """按当前请求作用域构建图；关系两端都可见才允许进入遍历。"""
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )
        from neurova.cognitive_layers.memory_layer.graph_traversal import (
            GraphTraversal,
        )

        cfg = get_memory_settings()
        traversal = GraphTraversal(
            min_strength=float(cfg.get("graph.min_strength", 0.15))
        )
        visibleIds = {
            memoryId for memoryId, memory in self._memories.items()
            if self.isOwnedByRequestScope(memory)
        }
        relation_module = self._ensure_relation_module()
        for rel in relation_module.get_all():
            if rel.source_id not in visibleIds or rel.target_id not in visibleIds:
                continue
            traversal.add_relation(
                type(
                    "R",
                    (),
                    {
                        "source_id": rel.source_id,
                        "target_id": rel.target_id,
                        "relation_type": rel.relation_type.value
                        if hasattr(rel.relation_type, "value")
                        else str(rel.relation_type),
                        "strength": rel.strength,
                        "metadata": rel.metadata or {},
                    },
                )()
            )
        return traversal


    def traverse_relations(
        self, memory_id: str, method: str = "bfs", max_depth: int = 3
    ) -> Dict[str, Any]:
        """从指定记忆出发遍历关系图（graph.min_strength 过滤弱关系）

        Args:
            memory_id: 起始记忆 id
            method: "bfs" 或 "dfs"
            max_depth: 遍历深度

        Returns:
            {"nodes": [{"id", "content"}], "edges": [...], "paths": n}
        """
        from neurova.cognitive_layers.memory_layer.settings_config import (
            get_memory_settings,
        )

        cfg = get_memory_settings()
        traversal = self._ensure_graph_traversal()

        if method == "dfs":
            result = traversal.traverse_dfs(memory_id)
        else:
            result = traversal.traverse_bfs(memory_id)

        visited_ids = set(result.reachable_ids or [])
        if memory_id in self._memories and self.isOwnedByRequestScope(self._memories[memory_id]):
            visited_ids.add(memory_id)
        nodes = []
        for node_id in visited_ids:
            mem = self._memories.get(node_id)
            if mem is not None and self.isOwnedByRequestScope(mem):
                # U2 读侧透明解密：图谱节点是用户可见读出口（与 to_dict 同一出口解密）
                nodes.append({"id": node_id, "content": mem.plaintextContent()})
        return {
            "source": memory_id,
            "method": method,
            "max_depth": max_depth,
            "min_strength": float(cfg.get("graph.min_strength", 0.15)),
            "nodes": nodes,
            "edges": [
                {
                    "source": rel.source_id,
                    "target": rel.target_id,
                    "type": rel.relation_type.value
                    if hasattr(rel.relation_type, "value")
                    else str(rel.relation_type),
                    "strength": rel.strength,
                }
                for path in (result.paths or [])
                for rel in path.relations
            ],
            "path_count": len(result.paths or []),
        }


    def analyze_causal(
        self, memory_id: str, target_id: Optional[str] = None, includeLoops: bool = False
    ) -> Dict[str, Any]:
        """在记忆关联图上做因果分析（多跳链/效应传播/根因/解释/环检测）。

        读侧沿用 `_ensure_graph_traversal()`（与 `traverse_relations` 同源）；live 关系
        枚举产出的是 `cause`（单数），`CausalReasoningEngine` 同批补认该类型。
        """
        from neurova.cognitive_layers.memory_layer.causal_reasoning import (
            CausalReasoningEngine,
        )

        engine = CausalReasoningEngine(self._ensure_graph_traversal())

        def _pairs(rows):
            return [
                {"memory_id": mid, "confidence": round(float(confidence), 6)}
                for mid, confidence in rows
            ]

        result: Dict[str, Any] = {
            "source": memory_id,
            "effects": _pairs(engine.predict_effects(memory_id)),
            "root_causes": _pairs(engine.find_root_causes(memory_id)),
            "summary": engine.get_causal_graph_summary(memory_id),
            "causal_loops": engine.detect_causal_loops() if includeLoops else [],
        }
        if target_id:
            chains = engine.find_causal_chain(memory_id, target_id)
            result["chains"] = chains
            result["explanation"] = (
                engine.explain_causality(memory_id, target_id) if chains else ""
            )
        return result


    def search_similar_memories(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        return self.recall(query=query, limit=limit)


    def _ensure_explainability_module(self):
        """懒加载 ExplainabilityModule（首次调用时初始化）"""
        if self._explainability_module is None:
            from neurova.cognitive_layers.memory_layer.modules.explainability_module import ExplainabilityModule

            self._explainability_module = ExplainabilityModule(max_explanations=100)
            self._explainability_module.init()
            logger.info("ExplainabilityModule lazily initialized")
        return self._explainability_module


    def explain_memory(self, memory_id: str) -> Dict[str, Any]:
        """解释记忆

        BUG-7 修复: 加 self._lock 保护读路径。
        """
        with self._lock:
            mem = self._memories.get(memory_id)
            if mem:
                # U2 读侧透明解密：解释面是用户可见读出口（与 to_dict 同一出口解密）
                return {
                    "memory_id": memory_id,
                    "content": mem.plaintextContent(),
                    "reason": "direct recall",
                }
            return {"memory_id": memory_id, "error": "not found"}


    def get_explanation_chain(self, **kwargs) -> List[Dict[str, Any]]:
        """获取解释链（委托到 ExplainabilityModule.get_explanations）"""
        module = self._ensure_explainability_module()
        explanations = module.get_explanations(limit=10)
        return [e.to_dict() for e in explanations]


    def visualize_chain(self, **kwargs) -> str:
        """可视化解释链（委托到 ExplainabilityModule.get_explanations 构建文本）"""
        module = self._ensure_explainability_module()
        explanations = module.get_explanations(limit=5)
        if not explanations:
            return "(no explanation chain available)"
        return "\n---\n".join(e.to_text() for e in explanations)


    def relate(
        self,
        source_id: str,
        target_id: str,
        relation_type: str = "related",
        weight: Optional[float] = None,
    ) -> bool:
        """建立记忆间关系（委托到 RelationModule.add_relation）

        P-1 修复: 增加 weight 参数, 映射到 RelationModule.add_relation 的 strength。
        RelationModule 用 strength 表示关系强度 (0.0-1.0), 与 weight 同义。

        Args:
            source_id: 源记忆 ID
            target_id: 目标记忆 ID
            relation_type: 关系类型字符串（'similar'/'association' 等, 不合法时 fallback ASSOCIATION）
            weight: 关系权重 (0.0-1.0, 默认 None → 0.5)
        """
        module = self._ensure_relation_module()
        from neurova.cognitive_layers.memory_layer.modules.relation_module import RelationType

        try:
            rtype = RelationType(relation_type)
        except ValueError:
            rtype = RelationType.ASSOCIATION
        strength = 0.5 if weight is None else float(weight)
        module.add_relation(
            source_id=source_id, target_id=target_id, relation_type=rtype, strength=strength
        )
        return True


    def recall_with_associations(
        self, query: str = "", depth: int = 1, **kwargs
    ) -> List[Dict[str, Any]]:
        """检索记忆并附带关联（P-1 修复: query 可选, 默认空字符串）

        Args:
            query: 检索查询（可选, 默认空字符串返回全部按 limit 限制）
            depth: 关联展开深度（保留参数, 当前实现等价于 recall）
            **kwargs: 透传给 recall 的参数（category/limit/min_temperature 等）
        """
        return self.recall(query, **kwargs)


    def recall_graph(self, query: str, **kwargs) -> Dict[str, Any]:
        """检索记忆并构建关联图谱（委托到 RelationModule + recall）"""
        module = self._ensure_relation_module()
        # 先检索匹配的记忆
        recalled = self.recall(query=query, **kwargs)
        # 收集每条记忆的关系信息
        nodes = []
        edges = []
        for item in recalled:
            mem_id = item.get("id", "")
            nodes.append({"id": mem_id, "content": item.get("content", "")})
            # 获取该记忆的所有关系
            relations = module.get_all_relations(mem_id)
            for rel in relations:
                edges.append(
                    {
                        "source": rel.source_id,
                        "target": rel.target_id,
                        "type": rel.relation_type.value,
                        "strength": rel.strength,
                    }
                )
        return {
            "query": query,
            "nodes": nodes,
            "edges": edges,
            "stats": module.get_stats(),
        }
