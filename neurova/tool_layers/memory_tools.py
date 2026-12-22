# -*- coding: utf-8 -*-
"""记忆与上下文工具族。"""
import asyncio
import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def _resolveAgentId(agent: Any, default: str = "default") -> str:
    """延迟 import 的身份访问器（避免 tool_executor import 期包循环）。"""
    from neurova.agent.agent_identity import resolveAgentId

    return resolveAgentId(agent, default)

# ════════════════════════════════════════════════════════════════════
# SC-3 折叠时机判读块（context_status 回执）——长度纪律：判读块有界，
# 文本字段截断与整块上限均具名；只走模型主动查询面，不进上下文信封恒定注入。
# ════════════════════════════════════════════════════════════════════

#: 判读块内文本字段（ISO 时间戳、归因串等）的截断上限。
FOLD_TIMING_TEXT_BOUND = 96
#: 活跃教训计数的扫描窗（台账 kind=lesson 取最新 N 条判活跃，防无界扫描）。
FOLD_TIMING_LESSON_SCAN_LIMIT = 100
#: 判读块整块序列化长度上限——超出即降级为「判定 + 截断标记」，不塞大段状态。
FOLD_TIMING_BLOCK_MAX_CHARS = 4000


__all__ = ["MemoryToolsMixin"]


class MemoryToolsMixin:
    # P0-B2：recall 循环防护按会话分桶（避免并发会话共用一个 guard 互踩）
    _recall_guards: Dict[str, Any] = {}

    _recall_guards_lock = threading.Lock()

    #: SC-5：三条找回路径说明（工具名与 builtin_tools 注册面同域，不新造第二套说法）。
    _COMPRESS_RECALL_PATHS = (
        "recall_history(query=被折内容关键词)：按词模糊召回折叠台账原文",
        "pool_search(query=被折内容关键词)：对归档池语义检索（含被折叠原文）",
        "recall_context_span(covers_ref=回执引用)：按 covers_ref 确定性下钻，逐条取回被折原文",
    )

    # 审计 P1-E1：降级 MemoryManager 模块级缓存（原每次失败新建重对象，
    # 全表加载+建索引代价在每次工具调用重复支付）
    _fallback_memory_manager = None

    _fallback_memory_manager_lock = threading.RLock()

    async def _execute_recall_context_span(self, params: Dict) -> Dict:
        """按 `covers_ref` 确定性取回分层摘要覆盖的原文（Issue #90 · T-11d）。

        与 `recall_history` 的分工是本票的要点：那个是**模糊**召回（FTS/LIKE，
        允许召回不到，靠关键词匹配）；本工具是**确定性**直取（引用 → 索引 → 原文，
        不设门槛、不打相关性分）。工单 §12.5 第 3 条把"下钻靠相关性门槛碰运气"
        列为假实现，故这里没有退化路径 —— 取不到就如实报错并点名原因。

        全程只有一条寻址口径：`covers_ref` 由 `fold_index` 单点派生与解析，
        本方法不解析引用语法、也不重算 covers。
        """
        try:
            reference = str(params.get("covers_ref") or "").strip()
            if not reference:
                return {"error": "缺少 covers_ref：请粘贴摘要行尾部的引用串（形如 covers_ref=fold:2@会话）"}
            try:
                limit = int(params.get("limit", 200))
            except (TypeError, ValueError):
                limit = 200
            limit = max(1, min(limit, 500))

            orchestrator = getattr(self._agent, "context_orchestrator", None)
            pool = getattr(orchestrator, "context_pool", None) if orchestrator else None
            if pool is None:
                return {"error": "上下文池不可用，无法下钻分层摘要"}
            reader = getattr(pool, "drilldown", None)
            if not callable(reader):
                return {"error": "上下文池不支持分层摘要下钻（池版本过旧）"}

            # 下钻是同步的台账/索引直取（常驻集 + SQLite 持久兜底），
            # 下沉线程池——本工具已声明可并行，留在事件循环里会把成组批中
            # 同批全部兄弟一起卡住（与 file_read 的既证处置同口径）。
            span = await asyncio.to_thread(reader, reference, limit=limit)
            if not span.get("resolved"):
                # 解析不出引用 / 档位不存在：如实报错并附**本会话现有档位**，
                # 让模型能自行纠正引用，而不是盲重试（教义第 2 条：不伪装空结果）。
                available = [
                    layer["fold_seq"] for layer in pool.summaryLayers()
                ]
                return {
                    "error": f"covers_ref 下钻失败（{span.get('reason')}）",
                    "reason": span.get("reason"),
                    "covers_ref": reference,
                    "available_fold_seqs": available,
                }
            if not span["entries"]:
                return {
                    "success": False,
                    "error": (
                        f"该档位（fold_seq={span['fold_seq']}）的覆盖原文本轮不可见"
                        f"（{span.get('reason')}）"
                    ),
                    "reason": span.get("reason"),
                    "filtered": span.get("filtered", 0),
                    "unresolved": span.get("unresolved", []),
                }

            # 不静默：部分覆盖原文取不回时，把缺口条数与原因一并交给模型。
            return {
                "success": True,
                "fold_seq": span["fold_seq"],
                "level": span.get("level"),
                "count": len(span["entries"]),
                "filtered": span.get("filtered", 0),
                # 截断必须交给模型：covers 条数不设上限，长轨迹上一档覆盖上千条
                # 是常态；不报 `truncated` 就等于让模型以为"这就是全部"。
                "truncated": span.get("truncated", 0),
                "unresolved": span.get("unresolved", []),
                "reason": span.get("reason"),
                "originals": [
                    {
                        "content": entry["content"],
                        "turn_id": entry.get("turn_id"),
                        "session_id": entry.get("session_id"),
                        "hash": entry.get("hash"),
                    }
                    for entry in span["entries"]
                ],
            }
        except Exception as e:
            logger.warning("recall_context_span 执行失败: %s", e)
            return {"error": f"分层下钻失败: {e}"}

    async def _execute_context_compress(self, params: Dict) -> Dict:
        """B1（对照改进项）：模型自决触发折叠。

        与 `/compact` 命令、自动折叠共用同一折叠机构（`manual_compact` →
        `compact_window` → 分代推进 → 池归档）：折叠只影响视图，原文零丢失。
        回执带 invoked_by=model 与模型给的原因，进读数可归因。
        SC-5：折叠成功的回执附结构化召回指引（recall_guide：covers_ref +
        被折区间寻址字段 + 三条找回路径）——元认知支架的第二半，模型刚折完
        就知道去哪找回。
        """
        try:
            orchestrator = getattr(self._agent, "context_orchestrator", None)
            if orchestrator is None:
                return {"error": "上下文编排器不可用，无法执行主动折叠"}
            history = list(getattr(self._agent, "conversation_history", []) or [])
            reason = str(params.get("reason") or "model_invoked")
            receipt = await orchestrator.manual_compact(history)
            receipt["invoked_by"] = "model"
            receipt["reason"] = reason
            guide = self._compressRecallGuide(receipt)
            if guide:
                receipt["recall_guide"] = guide
            # 寻址信息已组装成 recall_guide，原始透传块不再留在工具回执里（单形）。
            receipt.pop("folded_ref", None)
            return receipt
        except Exception as e:
            logger.warning("context_compress 执行失败: %s", e)
            return {"error": f"主动折叠失败: {e}"}

    async def _execute_context_status(self, params: Dict) -> Dict:
        """B1（对照改进项）：上下文盘点（只读）——预算/折叠/池三面读数。

        SC-3：回执附「折叠时机判读」块（fold_timing）——增长门当前判定
        （单源复用 decideFoldTrigger）+ 元认知读数。只走模型主动查询面，
        不进上下文信封恒定注入（防元认知信息变常驻噪声）。
        """
        try:
            orchestrator = getattr(self._agent, "context_orchestrator", None)
            if orchestrator is None:
                return {"error": "上下文编排器不可用"}
            from neurova.context.window_compactor import estimate_window_tokens

            history = list(getattr(self._agent, "conversation_history", []) or [])
            health = {}
            try:
                health = dict(orchestrator.get_context_health() or {})
            except Exception:  # noqa: BLE001 - 健康面缺失不阻断盘点
                pass
            pool = getattr(orchestrator, "context_pool", None)
            pool_face = {}
            if pool is not None:
                try:
                    pool_face = pool.get_retention_stats()
                except Exception:  # noqa: BLE001
                    pool_face = {}
            total_tokens = estimate_window_tokens(history)
            budget_tokens = orchestrator._effectiveWindowBudget(
                orchestrator._resolve_window_token_budget()
            )
            receipt = {
                "window": {
                    "messages": len(history),
                    "tokens": total_tokens,
                    "budget_tokens": budget_tokens,
                },
                "fold": {
                    "generations": (health.get("fold_layers") or {}).get("levels", 0)
                    if isinstance(health.get("fold_layers"), dict)
                    else 0,
                    "last_reason": (health.get("fold_trigger") or {}).get("last_reason"),
                    "proactive_folds": (health.get("fold_trigger") or {}).get("proactive_folds", 0),
                    "integrity": health.get("fold_integrity"),
                },
                "pool": {
                    "resident": pool_face.get("resident_count"),
                    "archived_total": pool_face.get("archived_total"),
                    "ledger_rows": (pool_face.get("ledger") or {}).get("rows"),
                    "drawer": pool_face.get("drawer"),
                },
            }
            # SC-3：折叠时机判读（失败诚实点名，不阻断盘点其余读数）。
            try:
                receipt["fold_timing"] = self._foldTimingBlock(
                    orchestrator, history, total_tokens, budget_tokens
                )
            except Exception as e:  # noqa: BLE001 - 判读失败不阻断盘点
                logger.warning("fold_timing 判读失败: %s", e)
                receipt["fold_timing"] = {"error": f"折叠时机判读失败: {e}"}
            return receipt
        except Exception as e:
            logger.warning("context_status 执行失败: %s", e)
            return {"error": f"上下文盘点失败: {e}"}

    async def _execute_pool_search(self, params: Dict) -> Dict:
        """B9（对照改进项）：归档池语义检索——与视图抽屉同一打分面。"""
        try:
            query = str(params.get("query") or "").strip()
            if not query:
                return {"error": "缺少 query：请用自然语言描述要找的内容"}
            try:
                limit = int(params.get("limit", 8))
            except (TypeError, ValueError):
                limit = 8
            limit = max(1, min(limit, 50))
            orchestrator = getattr(self._agent, "context_orchestrator", None)
            pool = getattr(orchestrator, "context_pool", None) if orchestrator else None
            if pool is None:
                return {"error": "上下文池不可用，无法检索"}
            search = getattr(pool, "search", None)
            if search is None:
                return {"error": "池检索面未装配"}
            drops = search(query, limit=limit)
            return {
                "success": True,
                "query": query,
                "count": len(drops),
                "results": [
                    {
                        "content": str(getattr(d, "content", "")),
                        "source": str(getattr(getattr(d, "source", None), "value", getattr(d, "source", ""))),
                        "created_at": str(getattr(d, "created_at", "")),
                        "tags": list(getattr(d, "tags", []) or []),
                    }
                    for d in drops
                ],
            }
        except Exception as e:
            logger.warning("pool_search 执行失败: %s", e)
            return {"error": f"池检索失败: {e}"}

    async def _execute_recall_history(self, params: Dict) -> Dict:
        """召回历史上下文（P1-1③ + P1-#6 双模式）。

        直取模式（传 tool_call_id）：按硬地址在会话 metadata.tool_calls 台账
        精确匹配（溢出条目顺 offload_path 读回工作区文件全文），未命中/文件
 缺失如实报错并附预览——禁止伪装空结果。
        子串模式（仅 query）：经 context_pool.recall_evicted 内存台账（本进程
        驱逐）+ 持久台账（SQLite FTS，覆盖重启前历史）双源模糊召回（原语义）。
        """
        try:
            tool_call_id = str(params.get("tool_call_id") or "").strip()
            if tool_call_id:
                return await self._recall_by_call_id(tool_call_id, params)

            # 整取模式：蜂群终态信封的 transcript 指针按 (agent_id, session_id) 寻址。
            # 只在**显式给出 agent_id** 时进这条分支——不带它的旧调用（含只给 session_id
            # 的模糊召回）语义逐字不变。
            targetAgentId = str(params.get("agent_id") or "").strip()
            if targetAgentId:
                return await self._recallSessionTranscript(targetAgentId, params)

            query = (params.get("query") or "").strip() or None
            try:
                limit = int(params.get("limit", 10))
            except (TypeError, ValueError):
                limit = 10
            limit = max(1, min(limit, 50))

            orchestrator = getattr(self._agent, "context_orchestrator", None)
            pool = getattr(orchestrator, "context_pool", None) if orchestrator else None
            if pool is None:
                return {"error": "上下文池不可用，无法召回历史"}

            # 召回是同步的双源读取（本进程常驻台账 + SQLite 持久台账，见
            # `ContextPool.recall_evicted`），下沉线程池——理由同上。
            recalled = await asyncio.to_thread(pool.recall_evicted, query=query, limit=limit)

            # P1-a：召回循环防护——同轮同查询同结果拒绝（防模型死循环重试）
            # P0-B2：guard 按 session_id 分桶（原挂在单例 Agent 实例上，并发
            # 会话的 turn 判断与指纹重置互相覆盖）
            from neurova.agent.recall_loop_guard import RecallLoopGuard, compute_digest

            _session_id = getattr(self._agent, "current_session_id", None) or "default"
            guard = self._get_recall_guard(_session_id)
            # 轮次感知：turn_count 变化 = 新对话轮 → 重置指纹（自包含，不依赖管线显式调用）
            current_turn = getattr(self._agent, "turn_count", 0) or 0
            if getattr(guard, "_last_turn", None) not in (None, current_turn):
                guard.reset()
            guard._last_turn = current_turn
            digest = compute_digest(
                [
                    {
                        "turn_id": (getattr(c, "metadata", None) or {}).get("turn_id"),
                        "content": getattr(c, "content", ""),
                    }
                    for c in recalled
                ]
            )
            allowed, deny_reason = guard.record_and_check(query, limit, digest)
            if not allowed:
                logger.info("recall_history 被循环防护拦截: query=%r", query)
                return {"success": False, "error": deny_reason}

            return {
                "success": True,
                "count": len(recalled),
                "recalled": [
                    {
                        "content": getattr(c, "content", ""),
                        "turn_id": (getattr(c, "metadata", None) or {}).get("turn_id"),
                        "recalled_from": (getattr(c, "metadata", None) or {}).get(
                            "recalled_from", "memory_ledger"
                        ),
                    }
                    for c in recalled
                ],
            }
        except Exception as e:
            logger.warning("recall_history 执行失败: %s", e)
            return {"error": f"召回失败: {e}"}

    async def _execute_recall_query(self, params: Dict) -> Dict:
        """受限 Python 表达式查询。

        取数与 `recall_history` 同源（context_pool.recall_evicted，本进程台账
        + SQLite 持久台账），条目投影成只读 dict 列表后交给带资源预算的白名单
        解释器做组合/统计/过滤。表达式不调用 `eval`，禁止可变方法，迭代、分配与
        执行时间都有硬上限；失败由工具结果如实回传。
        """
        expression = str(params.get("expression") or "")
        if not expression.strip():
            return {"error": "expression 不能为空"}

        query = (params.get("query") or "").strip() or None
        try:
            limit = int(params.get("limit", 200))
        except (TypeError, ValueError):
            limit = 200
        limit = max(1, min(limit, 500))

        orchestrator = getattr(self._agent, "context_orchestrator", None)
        pool = getattr(orchestrator, "context_pool", None) if orchestrator else None
        if pool is None:
            return {"error": "上下文池不可用，无法召回历史"}

        recalled = await asyncio.to_thread(pool.recall_evicted, query=query, limit=limit)
        items = [
            {
                "content": getattr(c, "content", ""),
                "turn_id": (getattr(c, "metadata", None) or {}).get("turn_id"),
                "recalled_from": (getattr(c, "metadata", None) or {}).get(
                    "recalled_from", "memory_ledger"),
            }
            for c in recalled
        ]
        try:
            from neurova.tools.recall_expression import runRecallExpression

            result = runRecallExpression(expression, items)
        except Exception as e:  # noqa: BLE001 - 校验/求值错误如实回传给模型自纠
            return {"error": str(e)}
        return {"success": True, "count": len(items), "result": result}

    async def _execute_memory_search(self, params: Dict) -> Dict:
        """执行记忆搜索（审计 P1-E1：同步 SQLite 检索经 to_thread 下沉线程池，
        不阻塞事件循环）"""
        try:
            query = params.get("query", "")
            category = params.get("category")
            limit = params.get("limit", 5)

            if not query:
                return {"error": "缺少搜索查询"}

            # 获取 MemoryManager
            if hasattr(self._agent, "memory_manager") and self._agent.memory_manager:
                memory_manager = self._agent.memory_manager
            else:
                memory_manager = self._get_fallback_memory_manager()

            # 执行搜索（同步 DB I/O 下线程池）
            memories = await asyncio.to_thread(
                memory_manager.recall,
                query=query,
                category=category,
                limit=limit,
            )

            # 格式化结果
            results = []
            for memory in memories:
                results.append(
                    {
                        "id": memory.get("id", ""),
                        "content": memory.get("content", ""),
                        "category": memory.get("category", ""),
                        "temperature": memory.get("temperature", 0.0),
                        "created_at": memory.get("created_at", ""),
                    }
                )

            return {
                "success": True,
                "results": results,
                "query": query,
                "category": category,
                "limit": limit,
                "count": len(results),
            }
        except Exception as e:
            logger.error("记忆搜索执行失败: %s", e)
            return {"error": f"记忆搜索执行失败: {str(e)}"}

    async def _execute_memory_reflect(self, params: Dict) -> Dict:
        """HS-14：证据式反思问答（显式工具调用，只读当前作用域；不接 proactive_recall）。

        与 REST 端点 POST /api/v1/memory/reflect 共用 evidence_reflect 单源；
        based_on 若显式传入，逐条校验必须在本轮检索集内（编造/跨作用域 id 拒绝）。
        """
        try:
            question = str(params.get("question") or "").strip()
            if not question:
                return {"error": "缺少 question"}
            memory_manager = getattr(self._agent, "memory_manager", None)
            if memory_manager is None:
                memory_manager = self._get_fallback_memory_manager()
            if memory_manager is None:
                return {"error": "缺少 memory_manager"}
            from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope
            from neurova.cognitive_layers.memory_layer.evidence_reflect import (
                resolveReflectLlmFn,
                runEvidenceReflect,
            )

            agent_id = _resolveAgentId(self._agent, "default")
            scopePair = (
                memory_manager.memoryScope()
                if callable(getattr(memory_manager, "memoryScope", None))
                else ("default", "default")
            )
            try:
                from neurova.core.identity_context import get_request_user_id

                requestUser = str(get_request_user_id() or "")
            except Exception:  # noqa: BLE001
                requestUser = ""
            try:
                from neurova.core.turn_context import get_turn_chat_scope

                chatScope = str(get_turn_chat_scope() or "direct")
            except Exception:  # noqa: BLE001
                chatScope = "direct"
            userId = requestUser or str(scopePair[1] or "default")
            neuserId = str(scopePair[0] or "default")
            scope = normalizeScope((agent_id, neuserId, userId, chatScope))
            rawBasedOn = params.get("based_on")
            if isinstance(rawBasedOn, str):
                rawBasedOn = [rawBasedOn]
            citedIds = list(rawBasedOn) if isinstance(rawBasedOn, list) else None
            result = await asyncio.to_thread(
                runEvidenceReflect,
                memory_manager,
                question,
                scope=scope,
                llm_fn=resolveReflectLlmFn(self._agent),
                cited_ids=citedIds,
            )
            return {"success": result.get("status") == "answered", **result}
        except Exception as e:
            logger.error("证据式反思问答执行失败: %s", e)
            return {"error": f"证据式反思问答执行失败: {str(e)}"}

    async def _execute_memory_probe(self, params: Dict) -> Dict:
        """M4：tool-first 多轮召回探针（只读，复用既有检索链单源）。

        retrieve 优先取 agent 的 `chat_pipeline.memory_retrieval_chain`（与聊天
        主链同源，作用域由链上各 adapter 收口，探针不自行扩域）；无链时诚实
        退回 `memory_manager.recall`。拆题走 `decomposeQuery` 单源。
        """
        try:
            question = str(params.get("question") or "").strip()
            if not question:
                return {"error": "缺少 question"}
            maxRounds = params.get("max_rounds", 2)

            pipeline = getattr(self._agent, "chat_pipeline", None)
            chain = getattr(pipeline, "memory_retrieval_chain", None) if pipeline else None
            llm = getattr(self._agent, "llm_client", None)

            from neurova.agent.memory_probe import decomposeQuery, probeMemory

            subQueries = await decomposeQuery(llm, question)

            async def _retrieve(query: str, limit: int):
                if chain is not None:
                    from neurova.agent.memory_retrieval_chain import RetrievalContext

                    result = await chain.retrieve(
                        RetrievalContext(
                            query=query,
                            limit=limit,
                            user_id=str(getattr(self._agent, "current_user_id", "") or ""),
                            session_id=None,
                            metadata={
                                "agent_id": _resolveAgentId(self._agent, "default")
                            },
                        )
                    )
                    memories = getattr(result, "memories", None) or []
                    return [
                        {
                            "memory_id": str(m.get("memory_id") or m.get("id") or ""),
                            "content": str(m.get("content") or ""),
                            "score": float(m.get("score") or 0.0),
                            "metadata": m.get("metadata") or {},
                        }
                        for m in memories
                    ]
                memory_manager = getattr(self._agent, "memory_manager", None)
                if memory_manager is None:
                    memory_manager = self._get_fallback_memory_manager()
                recalls = await asyncio.to_thread(
                    memory_manager.recall, query=query, limit=limit,
                )
                return [
                    {
                        "memory_id": str(m.get("id") or ""),
                        "content": str(m.get("content") or ""),
                        "score": float(m.get("score") or 0.0),
                        "metadata": m.get("metadata") or {},
                    }
                    for m in recalls
                ]

            outcome = await probeMemory(
                question,
                retrieve=_retrieve,
                decompose=lambda q: subQueries,
                maxRounds=maxRounds,
            )
            return {"success": outcome.get("status") != "error", **outcome}
        except Exception as e:  # noqa: BLE001 - 工具失败如实回传，不静默空
            logger.error("多跳召回探针执行失败: %s", e)
            return {"error": f"多跳召回探针执行失败: {str(e)}"}

    async def _execute_graph_search(self, params: Dict) -> Dict:
        """执行知识图谱检索（graphiti 对照批 C4）：walk=多跳事实走查，
        global/drift=社区图检索。同步 SQLite 走查经 to_thread 下沉线程池，
        不阻塞事件循环；租户/agent 域与检索链同口径收口。"""
        try:
            query = str(params.get("query") or "").strip()
            if not query:
                return {"error": "缺少查询语句（query）"}
            mode = str(params.get("mode") or "walk").strip().lower()
            if mode not in ("walk", "global", "drift"):
                return {"error": "不支持的 mode: %s（可选 walk/global/drift）" % mode}
            try:
                limit = max(1, min(int(params.get("limit", 8)), 50))
            except (TypeError, ValueError):
                limit = 8
            try:
                maxHops = max(2, min(int(params.get("max_hops", 2)), 4))
            except (TypeError, ValueError):
                maxHops = 2
            userId, agentIdRaw = self._agent_identity()
            agentId = str(agentIdRaw or "default")
            dept = self._callerDepartment(str(userId or "")) or {}
            tenantId = str(dept.get("tenant_id") or "default")

            from neurova.knowledge.foundation.knowledge_facts import (
                get_knowledge_fact_store,
            )

            store = get_knowledge_fact_store()
            if mode == "walk":
                from neurova.knowledge.foundation.graph_walk import (
                    GraphFactWalker,
                    GraphWalkConfig,
                )

                walker = GraphFactWalker(
                    store, agentId=agentId,
                    config=GraphWalkConfig(enabled=True, maxHops=maxHops,
                                           limit=limit),
                )
                hops = await asyncio.to_thread(
                    walker.walkFromQuery, query, maxHops, limit, None,
                    tenantId, None,
                )
                return {
                    "success": True,
                    "mode": "walk",
                    "query": query,
                    "results": hops,
                    "count": len(hops),
                }
            if mode == "global":
                from neurova.knowledge.community_graph import communityGlobalSearch

                hits = await asyncio.to_thread(
                    communityGlobalSearch, store, query, agentId, tenantId, limit
                )
                return {
                    "success": True,
                    "mode": "global",
                    "query": query,
                    "results": hits,
                    "count": len(hits),
                }
            from neurova.knowledge.community_graph import communityDriftSearch

            hits = await asyncio.to_thread(
                communityDriftSearch, store, query, agentId, tenantId, limit
            )
            return {
                "success": True,
                "mode": "drift",
                "query": query,
                "results": hits,
                "count": len(hits),
            }
        except Exception as e:
            logger.error("graph_search 执行失败: %s", e)
            return {"error": f"图谱检索执行失败: {str(e)}"}

    @classmethod
    def _get_recall_guard(cls, session_id: str):
        """取（或惰性建）会话专属的召回循环防护器。"""
        with cls._recall_guards_lock:
            guard = cls._recall_guards.get(session_id)
            if guard is None:
                from neurova.agent.recall_loop_guard import RecallLoopGuard

                guard = RecallLoopGuard()
                cls._recall_guards[session_id] = guard
            return guard

    async def _recall_by_call_id(self, tool_call_id: str, params: Dict) -> Dict:
        """P1-#6 直取模式：session 历史 metadata.tool_calls 台账按 call_id 精确取回。

        返回全文来源三态：内联 result 原文 / 溢出文件全文（offload_path 存在
        且文件在）/ 文件缺失（如实报 preview + 指针 + 原因，不伪装空结果）。
        """
        session_id = str(params.get("session_id") or "").strip() or getattr(
            self._agent, "current_session_id", ""
        ) or ""
        if not session_id:
            return {"error": "直取模式需要 session_id（当前无活动会话）"}
        repo = getattr(self._agent, "session_repo", None)
        if repo is None:
            from neurova.session_repository import get_session_repository

            repo = get_session_repository()
        # 台账按**会话属主**读：写侧 `mem_core.save_to_session` 落在
        # `<sessions>/<config.agent_id>/` 下，空 agent_id 会被
        # `SessionManager._get_session_dir` 归入 `default/` 目录 ——
        # 用空值读等于去别的目录找一个刚落下的硬地址，直取恒落空
        # （T-10a 的 `tool_call_id` 与 T-10b 的重建都以它为唯一寻址）。
        # 属主派生复用本模块既有的 `_agent_identity()`，不另写第二份判据。
        _user_id, _owner_id = self._agent_identity()
        # 调用方点名属主时按它读：蜂群下钻的目标会话落在**子 Agent** 的目录下，
        # 用主 Agent 的属主去读等于换一个目录找同一个地址。缺省形态不动——Issue #90
        # 那条判据钉的就是「不带 agent_id 时读侧必须用当前属主，不得用空值」。
        _targetAgentId = str((params or {}).get("agent_id") or "").strip()
        if _targetAgentId:
            _owner_id = _targetAgentId
        history = repo.get_history(
            agent_id=str(_owner_id or ""), session_id=session_id
        ) or []
        entry = None
        for msg in reversed(history):
            for tc in ((msg or {}).get("metadata") or {}).get("tool_calls") or []:
                if (tc or {}).get("tool_call_id") == tool_call_id and tc.get("type") == "tool_result":
                    entry = tc
                    break
            if entry:
                break
        if entry is None:
            return {"error": f"会话 {session_id} 台账中未找到调用 {tool_call_id}——确认 session_id/call_id 或改用 query 模糊召回"}

        offload_rel = entry.get("offload_path")
        if offload_rel:
            from pathlib import Path

            p = Path(str(offload_rel))
            ws = getattr(self._agent, "workspace_path", None)
            full = p if p.is_absolute() else (Path(ws) / p if ws else p)
            try:
                if full.exists():
                    return {
                        "mode": "direct",
                        "session_id": session_id,
                        "tool_call_id": tool_call_id,
                        "tool_name": entry.get("tool_name"),
                        "timestamp": entry.get("timestamp"),
                        "source": "offload_file",
                        "content": full.read_text(encoding="utf-8", errors="replace"),
                    }
            except OSError as e:
                return {
                    "error": f"溢出文件不可读（{e}）",
                    "mode": "direct",
                    "tool_call_id": tool_call_id,
                    "preview": str(entry.get("result") or ""),
                    "offload_path": str(offload_rel),
                }
            return {
                "error": "溢出文件不存在（工作区可能已清理）——返回内联预览",
                "mode": "direct",
                "tool_call_id": tool_call_id,
                "preview": str(entry.get("result") or ""),
                "offload_path": str(offload_rel),
            }
        return {
            "mode": "direct",
            "session_id": session_id,
            "tool_call_id": tool_call_id,
            "tool_name": entry.get("tool_name"),
            "timestamp": entry.get("timestamp"),
            "source": "session_ledger",
            "content": entry.get("result"),
        }

    async def _recallSessionTranscript(self, agentId: str, params: Dict) -> Dict:
        """整取模式：按 (agent_id, session_id) 取回那条会话的全部原文。

        蜂群旁路只投终态信封与指针，正文靠这里下钻取回。走 `get_history` 的日期
        聚合口——它自己扫该会话在各日期文件里的分片，调用方无须知道
        `session_<id>_<date>.json` 这个落盘命名。取不到就如实报错并点名该核对
        哪两个字段，不伪装空结果为成功（那条会话确实可能还没落盘）。
        """
        sessionId = str(params.get("session_id") or "").strip()
        if not sessionId:
            return {
                "error": "整取模式需要 session_id（取终态信封 transcript.session_id 的值）"
            }

        repo = getattr(self._agent, "session_repo", None)
        if repo is None:
            from neurova.session_repository import get_session_repository

            repo = get_session_repository()

        history = await asyncio.to_thread(
            repo.get_history, agent_id=agentId, session_id=sessionId
        ) or []
        if not history:
            return {
                "error": f"会话 {sessionId}（agent_id={agentId}）没有可读记录——"
                         "核对信封 transcript 里的 agent_id/session_id，"
                         "或改用 tool_call_id 直取单条"
            }
        return {
            "mode": "transcript",
            "agent_id": agentId,
            "session_id": sessionId,
            "count": len(history),
            "messages": history,
        }

    @classmethod
    def _compressRecallGuide(cls, receipt: Dict) -> Dict:
        """SC-5：把 manual_compact 透传的寻址信息（folded_ref）组装成回执里的
        结构化召回指引——模型刚折叠完就知道"压掉的去哪了、怎么找回"。

        指引必须**可执行**：covers_ref 由 fold_index 单点派生（与视图摘要行内联
        引用同一出处），可直接被 recall_context_span 解析下钻（往返闭环），不给
        不可解析的提示文案。无寻址信息（本轮没推进任何带 covers 的代）时不造
        指引——编一个引用出来就是伪造寻址能力。指引只在工具回执层加：
        手动 /compact 的折叠行为与严格变小守卫口径不变。
        """
        foldedRef = receipt.get("folded_ref") or {}
        ref = str(foldedRef.get("covers_ref") or "")
        if not ref:
            return {}
        return {
            "covers_ref": ref,
            "turn_range": list(foldedRef.get("turn_range") or []),
            "covered_count": int(foldedRef.get("covered_count") or 0),
            # 编排器透传侧已按 FOLDED_REF_HASH_SAMPLES 封顶（单一上限出处）。
            "hash_samples": [str(h) for h in (foldedRef.get("hash_samples") or [])],
            "paths": list(cls._COMPRESS_RECALL_PATHS),
        }

    def _foldTimingBlock(
        self, orchestrator, history: List[Dict], total_tokens: int, budget_tokens: int
    ) -> Dict:
        """SC-3：折叠时机判读块——单源判定 + 四判据读数 + 元认知状态。

        判定直接复用 `fold_trigger.assessFoldTrigger`（内部即
        `decideFoldTrigger`，不写第二套判据）；增量基线取编排器当前会话槽
        （`foldTriggerBaseline`，与 `_apply_window_budget` 判定点同源）。
        """
        from neurova.context.fold_trigger import assessFoldTrigger

        baseline = orchestrator.foldTriggerBaseline()
        readout = assessFoldTrigger(
            total_tokens=total_tokens,
            budget_tokens=budget_tokens,
            last_fold_tokens=int(baseline.get("last_fold_tokens") or 0),
            last_fold_msgs=int(baseline.get("last_fold_msgs") or 0),
            total_msgs=len(history),
        )
        decision = readout.decision
        block = {
            "should_fold": bool(decision.should_fold),
            "reason": str(decision.reason)[:FOLD_TIMING_TEXT_BOUND],
            "gate_enabled": bool(readout.gate_enabled),
            "criteria": {
                "occupancy": {
                    "value": round(float(decision.occupancy), 4),
                    "threshold": readout.floor,
                    "met": bool(readout.occupancy_met),
                },
                "growth_tokens": {
                    "value": int(decision.growth_tokens),
                    "threshold": int(readout.growth_floor_tokens),
                    "met": bool(readout.growth_tokens_met),
                },
                "growth_msgs": {
                    "value": int(decision.growth_msgs),
                    "threshold": int(readout.growth_min_msgs),
                    "met": bool(readout.growth_msgs_met),
                },
                "foldable_msgs": {
                    "value": int(readout.foldable_msgs),
                    "threshold": int(readout.keep_min_messages),
                    "met": bool(readout.mass_met),
                },
            },
            "metacognition": self._metacognitionBlock(),
        }
        # 长度纪律（具名常量上限）：超限即降级为判定 + 截断标记，不塞大段状态。
        try:
            serialized = len(json.dumps(block, ensure_ascii=False))
        except (TypeError, ValueError):
            serialized = FOLD_TIMING_BLOCK_MAX_CHARS + 1
        if serialized > FOLD_TIMING_BLOCK_MAX_CHARS:
            return {
                "should_fold": bool(decision.should_fold),
                "reason": str(decision.reason)[:FOLD_TIMING_TEXT_BOUND],
                "truncated": True,
            }
        return block

    def _metacognitionBlock(self) -> Dict:
        """SC-3：元认知读数块——全部取自既有读数面（MetaLedger/SelfModelEngine）。

        - 未编译事件数：`events_since_last_reflect`（台账持久判定，重启不丢）；
        - 距上次反思：台账 `reflection_history` 最近一条的时间差（时间面）；
          轮数面透出当前轮次计数与引擎的到点判定 `reflect_due`（轮次门输入
          原样透出，不另造"距上次反思轮数"的第二套推算——台账未记反思时刻
          的轮次游标，推算必是猜）；
        - 活跃 lesson 计数：台账 kind=lesson 未过期计数（与
          `check_tool_advisory` / metacognition_api._lesson_active 同口径：
          expires_at 缺省视为活跃，过期不计）。
        """
        from neurova.cognitive_layers.meta_cognition_layer.self_model import (
            get_self_model_engine,
        )

        _user_id, agent_id = self._agent_identity()
        resolved_id = str(agent_id or "default")
        engine = get_self_model_engine(resolved_id)
        ledger = engine.ledger
        uncompiled_events = int(engine.events_since_last_reflect())
        last_reflect = (ledger.reflection_history(resolved_id, limit=1) or [None])[0]
        last_reflect_at = None
        seconds_since = None
        if isinstance(last_reflect, dict) and last_reflect.get("created_at"):
            created_at = str(last_reflect["created_at"])
            last_reflect_at = created_at[:FOLD_TIMING_TEXT_BOUND]
            try:
                delta = datetime.now(timezone.utc) - datetime.fromisoformat(created_at)
                seconds_since = round(max(0.0, float(delta.total_seconds())), 3)
            except (TypeError, ValueError):
                seconds_since = None
        turn_count = getattr(self._agent, "turn_count", 0)
        if not isinstance(turn_count, int):
            turn_count = 0
        active_lessons = 0
        records = ledger.list_records(
            agent_id=resolved_id, page=1, size=FOLD_TIMING_LESSON_SCAN_LIMIT, kind="lesson"
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        for item in records.get("items", []):
            expires_at = (item.get("metadata") or {}).get("expires_at")
            if expires_at and str(expires_at) < now_iso:
                continue
            active_lessons += 1
        return {
            "uncompiled_events": uncompiled_events,
            "last_reflect_at": last_reflect_at,
            "seconds_since_last_reflect": seconds_since,
            "turn_count": turn_count,
            "reflect_due": bool(engine.reflect_due(turn_count)),
            "active_lessons": active_lessons,
        }

    @classmethod
    def _get_fallback_memory_manager(cls):
        if cls._fallback_memory_manager is None:
            with cls._fallback_memory_manager_lock:
                if cls._fallback_memory_manager is None:
                    from neurova.cognitive_layers.memory_layer.manager import (
                        MemoryManager,
                    )

                    cls._fallback_memory_manager = MemoryManager()
        return cls._fallback_memory_manager
