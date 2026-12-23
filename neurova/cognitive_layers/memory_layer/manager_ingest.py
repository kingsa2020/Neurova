"""MemoryManager 写入、历史导入、分类与联想线索工具族。"""
from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional, Tuple

from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName
from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol
from neurova.cognitive_layers.memory_layer.models import (
    EmotionType,
    LifecycleStage,
    Memory,
    MemoryCategory,
    MemoryOrigin,
    MemoryPerspective,
    MemoryType,
)
from neurova.core.content_identity import normalized_key
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ['MemoryIngestMixin']




def _ingest_memory_id(identity_key: str, owner: str = "") -> str:
    """导入行的确定性主键：同一 `identity_key` **在同一属主下**反复导入命中同一行（幂等靠它）。

    属主要并进哈希输入：只由 `identity_key` 决定 id 时，同一条历史被导入给两个 owner 会算出
    **同一个业务 id**——持久层自 §6-229 起按作用域限定行存（不互相覆盖），但关键词倒排与
    运行期向量索引仍按业务 id 建单槽（`semantic_search.py:199/217/230`、
    `unified_vector_store.py:690-706`），于是后导入那份把前一份的索引位顶掉，检索面少一条事实。
    修在产生该 id 的这一侧（教义第 1 条），而不是给索引层处处加作用域键（那要动召回读面一整片）。
    `ing-` 前缀是撤销口径与既有判据认的形状，只改哈希输入、不改外壳。
    """
    import hashlib

    keyed = "%s\x1f%s" % (owner, identity_key)
    return "ing-" + hashlib.sha256(keyed.encode("utf-8")).hexdigest()[:16]



def _parse_import_ts(value: str) -> datetime.datetime:
    """历史时间戳照原样落库；解析不了的退到 now 并留警，不静默造一个假时间。"""
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        logger.warning("导入记录时间戳无法解析 (%r)，按当前时间落库", value)
        return datetime.datetime.now(datetime.timezone.utc)






def _labelValue(value: Any) -> str:
    """枚举/字符串统一取其值（`MemoryType`/`MemoryCategory`/`EmotionType` 都是 str 枚举，
    而行上可能是其中任一种形态，也可能是裸字符串——线索词表只认字符串键）。"""
    return str(getattr(value, "value", value) or "")



def _coerce_validity_moment(value) -> Optional[datetime.datetime]:
    """C6：remember 窗口入参宽容解析——datetime 原样、ISO 串解析、
    None/空串归 None（永远有效）。不可解析串显式报错（诚实拒绝），
    不静默吞成 NULL 把「写错的有效期」变成「永远有效」。"""
    if value is None:
        return None
    if isinstance(value, datetime.datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    parsed = datetime.datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed


def _coerce_event_moment(value) -> Optional[datetime.datetime]:
    """T1：双时间戳入参宽容解析——与 `_coerce_validity_moment` 同口径
    （datetime 原样、ISO 串解析、None/空串归 None）。不可解析串显式报错。"""
    return _coerce_validity_moment(value)


class MemoryIngestMixin:


    # ────── Core Memory Operations ──────

    # 内容门只对"仍在服务"的记忆生效：已遗忘/归档的旧行不充当拦截目标，
    # 否则重新学到同一句会被改道回一条死行（链 B 的 supersede 语义依赖这点）。
    _CONTENT_GATE_STAGES = (
        LifecycleStage.ACTIVE,
        LifecycleStage.CONSOLIDATED,
        LifecycleStage.CRYSTALLIZED,
    )

    def _content_gate_key(self, mem: Memory) -> Optional[Tuple[str, ...]]:
        """既有记忆的内容门键；已出服务期或无内容身份时返回 None。"""
        if mem.lifecycle_stage not in self._CONTENT_GATE_STAGES:
            return None
        from neurova.collaboration.memory_scope import scope_from_metadata

        return self._gate_key(
            mem.agent_id,
            mem.neuser_id,
            mem.user_id,
            scope_from_metadata(mem.metadata),
            mem.content,
            mem.category,
            mem.memory_type,
            mem.perspective,
            mem.origin,
        )

    def _gate_key(
        self,
        agent_id: str,
        neuser_id: str,
        user_id: str,
        chat_scope: str,
        content: str,
        category: Any,
        memory_type: Any,
        perspective: Any,
        origin: Any,
    ) -> Optional[Tuple[str, ...]]:
        """门键 = 作用域三元组 + 归一化内容 + 读取侧据以区分行的分类维度。

        分类维度必须进键：同文本但 origin/类型/分类/视角不同是两条语义不同的
        记忆（检索按 origin 降权、按 category/memory_type 过滤），合并等于丢
        一条。生命周期阶段与温度/重要度/情感是"同一事实的可变状态"，不进键。
        归一后为空（纯空白/纯标点）不携带内容身份 ⇒ 返回 None，不拦截。
        """
        text = normalized_key(content)
        if not text:
            return None
        return (
            agent_id,
            neuser_id,
            user_id,
            chat_scope,
            text,
            *(str(getattr(v, "value", v)) for v in (category, memory_type, perspective, origin)),
        )

    def _ensure_content_index(self) -> None:
        """首次写入前按当前快照建索引（含从持久层载入的行，故门跨重启生效）。"""
        if self._content_index_ready:
            return
        self._content_index = {}
        # P2 §3.3-1（M-06 口径）：快照持锁
        with self._lock:
            snapshot = list(self._memories.values())
        for mem in snapshot:
            key = self._content_gate_key(mem)
            if key is not None:
                self._content_index.setdefault(key, mem.id)
        self._content_index_ready = True

    def _content_gate_lookup(self, key: Optional[Tuple[str, ...]]) -> Optional[str]:
        """命中既有同内容活跃记忆的 id；无内容身份（key=None）时返回 None。"""
        if key is None:
            return None
        hit = self._content_index.get(key)
        if hit is None:
            return None
        mem = self._memories.get(hit)
        if mem is not None and self._content_gate_key(mem) == key:
            return hit
        # 自愈：目标行已被删除/遗忘/归档，键重新开放
        del self._content_index[key]
        return None

    def _sync_content_index(
        self, mem: Memory, old_key: Optional[Tuple[str, ...]]
    ) -> None:
        """行内容/阶段变更后跟随索引：撤掉旧键、登记新键。

        旧键由调用方在改动**前**取好（O(1) 归一化），避免为找旧键扫全索引——
        睡眠整合会成批改写内容。只做跟随不做合并：把某行改成与另一行同键时，
        不得顺手删掉任何一行（那是把"改一条记忆"放大成"丢一条记忆"）。

        本方法只管**去重门**。live 行的内容变更一律走 `_applyContentChange()`，
        它才是三条读路（关键词倒排 / 召回向量库 / 持久层 embedding）的跟随点。
        """
        self._ensure_content_index()
        if old_key is not None and self._content_index.get(old_key) == mem.id:
            del self._content_index[old_key]
        key = self._content_gate_key(mem)
        if key is not None:
            self._content_index[key] = mem.id

    def _applyContentChange(self, mem: Memory, newContent: str) -> None:
        """live 记忆内容变更的唯一入口：改行 + 重算向量 + 跟随全部检索面。

        根因（本批抓到，判据见
        `tests/performance/memory/test_longTermMemoryBaselineGate.py`）：
        `update_memory` 与语义压缩写回此前各写各的 `mem.content`，两处都只落行与
        持久层，检索面一根都不跟——
        1. 关键词倒排停在旧词面：`semantic_search.upsert_memory_index()` 的 docstring
           明写着为"content 变更场景"设计（先 remove 再 insert），但全仓没有任何内容
           变更路径调用它，于是旧问法照样命中、新问法只靠"整句查询子串"兜底；
        2. 召回向量库永久留旧向量：`_semantic_recall` 每查询调
           `store.index_memories(..., incremental=True)`，而该方法按 id 去重跳过既有
           id（`register_runtime_vector_store` 的 docstring 自己写着这条限制），
           所以必须先把该 id 从库里摘掉，下一次查询才会按新内容重编；
        3. 持久层 `embedding` 列不重算：睡眠固化按旧向量合簇，读数上是"有向量、
           只是不相似"，缺陷从此不可见（教义第 2 条）；
        4. 线索表里该记忆的**规则线索与模型线索**都是旧内容的产物，留着就是拿
           旧文本的抽象替新文本作召回依据；连同"已问过模型"的封条一起撤掉，
           让该行重新进待生成池。

        新向量算不出时 `mem.embedding` 置空而非沿用旧值：留旧向量是第二个
        "看上去有、其实是错的"状态；置空后合簇侧按「任一侧无嵌入不合」自然跳过它。
        """
        # U2 读侧配套（2026-11-17）：encrypt 标记行的内容变更必须维持
        # 「metadata._security.encrypted=fernet ⇔ 行内容是密文」不变量——旧内容
        # 是密文，替换进来的明文若原样落行，读侧按标记解密必然抛错，这条记忆
        # 从此读不出（教义第 1 条：修在产生不一致的这一侧）。标记是行自带属性，
        # 按标记处置而非重查当下写处置开关：运维把
        # NEUROVA_MEMORY_SECURITY_WRITE_ACTION 翻回 log_only，不得把已加密行
        # 降级成「明文+标记」的坏行。加密器缺席时 encrypt_sensitive_content
        # 点名拒绝（security.py），不会静默明文落行。
        secMeta = (mem.metadata or {}).get("_security") or {}
        oldContent = mem.content
        if isinstance(secMeta, dict) and secMeta.get("encrypted") == "fernet" and newContent:
            from neurova.cognitive_layers.memory_layer.security import (
                EncryptionMethod,
                get_memory_security,
            )

            newContent, _method = get_memory_security().encrypt_sensitive_content(
                newContent, EncryptionMethod.FERNET
            )
        mem.content = newContent
        mem.embedding = self._embeddingForNewRow(newContent)
        self._persist_memory(mem)
        # T2 溯源接线（2026-12-15）：正文改写落一条 content_update，存改写前原文
        if oldContent != newContent:
            self._recordProvenance(
                mem, transformations="content_update", originalContent=oldContent
            )

        store = self._associationCues
        if store is not None:
            store.purgeForMemory(mem.id)
            store.dropAttempt(mem.id)
        self.invalidateAssociationCueIndex()
        self._attachRuleAssociationCues(mem)
        # 改写后的关键词/向量/运行期召回面统一走同一同步入口
        self._syncMemoryRecallIndexes(mem, contentChanged=True)

    def _dropFromRecallVectorStores(self, memoryId: str) -> None:
        """从按隔离键缓存的召回向量库里摘掉该条，令下一次查询按新内容重编。

        遍历全部已缓存作用域：`agent_wide=True` 是管理页口径，可以改到他人
        neuser/user 的行，只按调用现场三元组摘一个库会漏掉真正持有它的那个。
        """
        for store in getattr(self, "_vector_stores", {}).values():
            try:
                store.remove_documents(lambda indexed_id: indexed_id == memoryId)
            except Exception:  # noqa: BLE001 - 摘除失败由下一次全量重建收敛
                logger.debug("召回向量库摘除失败: %s", memoryId, exc_info=True)

    def _syncMemoryRecallIndexes(
        self,
        mem: "Memory" = None,
        *,
        memoryId: str = "",
        removed: bool = False,
        contentChanged: bool = False,
        keywordCues: Optional[List[str]] = None,
    ) -> None:
        """单条记忆的召回索引同步唯一入口。

        写入 / 内容改写 / 删除 / 重载四条路径都从这里走：关键词倒排、按隔离键
        缓存的召回向量库、运行期（MoE）向量库各只维护一处同步逻辑。任何一条
        路径单独写第二套同步，就会在另一条路径漏掉某个索引面。
        """
        mid = str(memoryId or (getattr(mem, "id", "") or ""))
        if not mid:
            return
        try:
            from neurova.cognitive_layers.memory_layer.semantic_search import (
                get_semantic_search,
            )

            search = get_semantic_search()
            if removed:
                search.remove_memory_index(mid)
            elif mem is not None:
                cues = keywordCues
                if cues is None:
                    try:
                        cues = [cue["cue_text"] for cue in self.get_associationCues(mid)]
                    except Exception:  # noqa: BLE001 - 线索缺席只影响词面扩展
                        cues = []
                search.upsert_memory_index(mem.to_dict(), cues=cues)
        except Exception:  # noqa: BLE001 - 索引维护失败不阻断记忆写入/删除
            logger.debug("关键词索引同步失败: %s", mid, exc_info=True)
        if removed:
            self._dropFromRecallVectorStores(mid)
            self._sync_runtime_vector_store(memory_id=mid)
            return
        if mem is None:
            return
        if contentChanged:
            self._dropFromRecallVectorStores(mid)
            self._sync_runtime_vector_store(memory_id=mid)
        self._sync_runtime_vector_store(mem)

    def _embeddingForNewRow(self, content: str) -> Optional[List[float]]:
        """新行的向量在建行这一处算出来——该列的生产者从此不止一次性回填脚本一个。

        §6-215 那张三态票的甲案两年没接线：`remember()` 与 `_build_imported_memory()` 造
        `Memory` 时都不填 `embedding`，于是每一行新写入对睡眠固化永久不可见（甲3「任一侧
        无嵌入不合」，`sleep.py:_mergeAdmission`）。成本实测不是障碍：本地 ONNX
        （bge-small-zh-v1.5，512 维）暖调 3.2ms／次，冷加载 0.41s 每进程一次，且召回路
        `semantic_search.py:291` 用同一个单例，写入时通常已被暖好。

        算不出就留空，**不许写占位向量**：零向量会让 `cluster_by_similarity` 算出恒 0 的余弦，
        看上去"有向量、只是不相似"，缺陷从此在读数里不可见（教义第 2 条；与回填工具同口径）。
        """
        if not (content or "").strip():
            return None
        try:
            from neurova.embedding import get_embedding_engine

            engine = get_embedding_engine()
        except Exception as exc:  # noqa: BLE001 - 补嵌入失败不得阻断记忆写入
            logger.warning("嵌入引擎不可达，该行 embedding 留空: %s", exc)
            return None
        if engine is None:
            if not self._embeddingAbsentWarned:
                self._embeddingAbsentWarned = True
                logger.warning(
                    "嵌入引擎不可用（模型缺失或初始化失败）：新行不写 embedding，"
                    "固化对这些行不可见，直到引擎就绪或走 scripts/backfill_memory_embeddings.py"
                )
            return None
        # "算没算出向量"由引擎自己判（`encodeOrNone` 是那一处的单源）：零向量与真向量
        # 在这一步就分开，本行不再凭全零反推——反推要在这里重写一遍同一份判据。
        return engine.encodeOrNone(content)

    def _writeScope(
        self, metadata: Optional[Dict[str, Any]] = None, owner_user_id: str = "",
    ) -> tuple:
        """当前写入的四元作用域（HS-20：敏感策略与准入闸共用同一份）。"""
        from neurova.collaboration.memory_scope import scope_from_metadata

        neuser_id, user_id = self.memoryScope()
        scopedOwner = str(owner_user_id or "").strip()
        return (
            self._agent_id, scopedOwner or neuser_id, scopedOwner or user_id,
            scope_from_metadata(metadata),
        )

    def _screenWriteContent(
        self, content: str, *, origin: str, owner_user_id: str = "",
        metadata: Optional[Dict[str, Any]] = None,
    ):
        from neurova.memory_admission import enforceMemoryAdmission

        return enforceMemoryAdmission(
            content, origin=origin,
            scope=self._writeScope(metadata, owner_user_id),
        )

    def remember(
        self,
        content: str,
        # Issue #68：默认 None = "未声明"，不是"general/semantic"。
        # 原默认值把"没传"与"明确要求 general"混为一谈，自动分类无从下手
        # （99% 的行因此恒 general）。未声明且 auto_classify=True 时由唯一分类
        # 引擎推断；未声明且 auto_classify=False 时仍回落 general/semantic，
        # 与历史默认值等价。
        category: Optional[str] = None,
        memory_type: Optional[str] = None,
        temperature: Optional[float] = None,
        importance: Optional[float] = None,
        metadata: Optional[Dict[str, Any]] = None,
        emotion: Optional[str] = None,
        # M-7 修复: API 层显式接收的 4 个数据参数, 不再落入 kwargs 黑洞
        is_important: Optional[bool] = None,
        is_crystallized: Optional[bool] = None,
        emotion_score: Optional[float] = None,
        perspective: Optional[str] = None,
        # P1-9 来源信任分级: 闭集 owner/agent/untrusted/system, 写入时定级
        origin: Optional[str] = None,
        # Issue #68：这两个控制参数曾是 kwargs 黑洞（文档写了、实现没有）——
        # 现在显式入参并真的接线：auto_classify 触发分类推断，
        # classification_context 作为引擎的元数据（如 {"emotion": "joy"} 走情感亲和）。
        auto_classify: bool = False,
        classification_context: Optional[Dict[str, Any]] = None,
        # 显式入参而不是留在 kwargs：这是 AddMemoryRequest 对外的开关
        # （`api/endpoints/memory/base.py`），此前无人读取=声明与行为分叉。
        # 默认 True 与收口前的实际行为一致（自动标注一直在跑）。
        auto_analyze_emotion: bool = True,
        # P1-10 残留实装：共享组写入——行标记 shared（旧模式，本 agent 全员
        # 可见）或 share_group_ids（读者组有交集才可见），持久化进新列并由
        # isOwnedByRequestScope 仲裁。
        shared: bool = False,
        share_group_ids: Optional[List[str]] = None,
        # C6：fact 级有效期窗口（ISO 串或 datetime；None＝永远有效）
        valid_from: Optional[object] = None,
        valid_until: Optional[object] = None,
        # T1：双时间戳——occurred_at=事件发生时间（ISO 串或 datetime；缺省
        # 退化=mentioned_at）；mentioned_at=记录时间（缺省=写入时刻）。
        occurred_at: Optional[object] = None,
        mentioned_at: Optional[object] = None,
        **kwargs,
    ) -> str:
        """存储一条记忆

        内容门语义（工单 011，择一写明）：同一作用域内归一化后相同的表述**只保
        首条** —— 后到的同键写入返回既有 id、刷新 `updated_at`（再确认），不新增
        行也不另记计数。计数版语义落在 EKB `add_experience_record`（`seen_count`），
        两处口径不同是因为记忆行的温度/权重由衰减器持有，重复计数在此无消费方。

        自动分类（Issue #68 闭环）：`auto_classify=True` 时按
        `auto_classifier.MemoryAutoClassifier`（唯一引擎，词汇表 = models.py
        枚举）推断 category / memory_type / perspective，并**只补未声明项**——
        调用方显式传了就不覆盖（写入侧最了解自己那条是什么）。推断证据落
        `metadata["_auto_classified"] = {...,"inferred":[...],"confidence":float}`，
        使"这条分类是猜的"可复现、可审计；显式声明项不进 inferred。
        默认 False：既有调用方（管线/睡眠写回等，自己标好类型）行为不变，
        API 侧 `AddMemoryRequest.auto_classify` 默认 True 显式传入。
        """
        from neurova.memory_admission import (
            MemoryAdmissionPending,
            MemoryAdmissionRejected,
            sanitizeMemoryMetadata,
        )
        from neurova.cognitive_layers.memory_layer.memory_operation_log import (
            OPERATION_WRITE,
            OUTCOME_FAILED,
            OUTCOME_OK,
            OUTCOME_SKIPPED,
            recordMemoryOperation,
        )
        import time as _time

        _opStart = _time.perf_counter()
        writeScope = self._writeScope(metadata)
        metadata = sanitizeMemoryMetadata(
            metadata, origin="memory_manager.metadata", scope=writeScope,
        )
        # 认知安全门（C1 接线）：记忆写入咽喉单点——remember_with_trace 委托到此，
        # 全部生产方一轮覆盖。观察态记读数不改内容；enforce 态 sanitize 后落库；
        # 门故障放行原文（fail-open，绝不因安全面异常丢记忆）。
        if not getattr(self, "_memoryAdmissionGated", False):
            try:
                content = self._screenWriteContent(
                    content, origin="memory_manager.remember", metadata=metadata,
                )
            except Exception as exc:
                if getattr(self, "_hit_writeback", True):
                    outcome = (
                        OUTCOME_SKIPPED if isinstance(exc, MemoryAdmissionPending)
                        else OUTCOME_FAILED
                    )
                    recordMemoryOperation(
                        OPERATION_WRITE, outcome, reason=type(exc).__name__,
                        durationMs=(_time.perf_counter() - _opStart) * 1000.0,
                        scope=writeScope,
                    )
                raise
        try:
            from neurova.security.cognitive_security_gate import runMemoryWriteGuard

            content, _sec_reading = runMemoryWriteGuard(content)
        except Exception:  # noqa: BLE001 - 安全面故障不阻断记忆写入
            logger.debug("记忆安全门检查失败（放行原文）", exc_info=True)
        # 记忆安全面接线（审计 3.3-5 拍板）：MemorySecurity 的敏感检测/加密进
        # 写入咽喉。证据必记（metadata._security），处置按
        # SecurityConfig.sensitive_write_action（默认 redact：凭据脱敏后落库；
        # log_only/mask/encrypt 可显式切换）。fail-open 与认知安全门同姿态。
        try:
            from neurova.cognitive_layers.memory_layer.security import get_memory_security

            content, _security_meta = get_memory_security().screenForStorage(
                content, scope=writeScope,
            )
            if _security_meta.get("patterns"):
                metadata = dict(metadata or {})
                metadata["_security"] = _security_meta
                logger.info(
                    "记忆安全面读数: action=%s level=%s patterns=%s",
                    _security_meta.get("action"),
                    _security_meta.get("sensitivity"),
                    [p["name"] for p in _security_meta.get("patterns", [])],
                )
        except Exception as exc:  # noqa: BLE001 - 默认 fail-open 兼容；fail-closed 显式拒绝
            from neurova.cognitive_layers.memory_layer.security import (
                MemorySecurityFailure,
                memorySecurityFailClosed,
            )

            if memorySecurityFailClosed():
                try:
                    from neurova.security.audit_logger import (
                        AuditEventType,
                        AuditSeverity,
                        log_audit,
                    )

                    log_audit(
                        AuditEventType.SECURITY_EVENT,
                        AuditSeverity.HIGH,
                        user_id=str(writeScope[2] if len(writeScope) > 2 else ""),
                        action="memory_security.fail_closed",
                        details={
                            "operation": "screenForStorage",
                            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                            "scope": list(writeScope),
                        },
                        resource_type="memory",
                    )
                except Exception as auditExc:  # noqa: BLE001 - 审计失败不掩盖显式拒绝
                    logger.error("记忆安全 fail-closed 审计异常: %s", auditExc)
                raise MemorySecurityFailure(
                    f"记忆安全面 screenForStorage 失败（fail-closed，拒绝写入）: {exc}"
                ) from exc
            logger.debug("记忆安全面检查失败（放行原文）", exc_info=True)
        # 配置化默认值（memory-settings 配置页）: manager.new_memory_temperature /
        # new_memory_importance。默认 65（温度死锁修复：原 100 ≥ 高温不衰减
        # 阈值 80，新记忆从未真正参与衰减）；
        # 调用方显式传参时优先于配置。
        if temperature is None or importance is None:
            from neurova.cognitive_layers.memory_layer.settings_config import (
                get_memory_settings,
            )

            _cfg = get_memory_settings()
            if temperature is None:
                temperature = float(_cfg.get("manager.new_memory_temperature", 65.0))
            if importance is None:
                importance = float(_cfg.get("manager.new_memory_importance", 50.0))

        with self._lock:
            self._ensure_content_index()
            self._counter += 1
            mem_id = kwargs.get("id", f"mem_{self._counter:06d}")

            # 处理 emotion 参数
            emotion_val = EmotionType.NEUTRAL
            if emotion:
                try:
                    emotion_val = EmotionType(emotion) if isinstance(emotion, str) else emotion
                except (ValueError, KeyError):
                    emotion_val = EmotionType.NEUTRAL

            # ── 自动分类（Issue #68：让声明过的开关真正起作用）──────────────
            # 只补未声明项；推断证据落 metadata 供审计（分类是猜的就写清是猜的）。
            _auto_classify_evidence: Optional[Dict[str, Any]] = None
            if auto_classify:
                _auto_classify_evidence = self._infer_and_apply_classification(
                    content=content,
                    category=category,
                    memory_type=memory_type,
                    perspective=perspective,
                    context=classification_context,
                )
                if _auto_classify_evidence["inferred"]:
                    category = _auto_classify_evidence["values"]["category"]
                    memory_type = _auto_classify_evidence["values"]["memory_type"]
                    perspective = _auto_classify_evidence["values"]["perspective"]

            # 安全解析 memory_type（防御无效枚举值）
            # 工单 012：回落 SEMANTIC 不再静默——原声明进 metadata、计数进 _stats，
            # 行照存（按 D1"标无证据不砍量"：拒绝会把用户内容丢成一次 500）。
            _declared_memory_type: Optional[str] = None
            if isinstance(memory_type, str):
                try:
                    parsed_memory_type = MemoryType(memory_type)
                except (ValueError, KeyError):
                    logger.warning("Invalid memory_type '%s', falling back to SEMANTIC", memory_type)
                    parsed_memory_type = MemoryType.SEMANTIC
                    _declared_memory_type = memory_type
            elif memory_type is None:
                # None 直通会导致 _persist_memory 的 .value 炸掉（API 传 null 时触发）
                parsed_memory_type = MemoryType.SEMANTIC
            else:
                parsed_memory_type = memory_type

            # 安全解析 category（防御无效枚举值）
            # P-3 修复: 非法枚举字符串 fallback 到 GENERAL, 但在 metadata._original_category
            # 保留原始字符串, 使 recall(category="任意标签") 仍能匹配
            if isinstance(category, str):
                try:
                    parsed_category = MemoryCategory(category)
                except (ValueError, KeyError):
                    logger.warning("Invalid category '%s', falling back to GENERAL", category)
                    parsed_category = MemoryCategory.GENERAL
                    # Issue #68：与未知 memory_type 同纪律——回落留痕 + 计数可见
                    self._stats["unknown_category_count"] += 1
            elif category is None:
                # None 直通会导致 _persist_memory 的 .value 炸掉（API 传 null 时触发）
                parsed_category = MemoryCategory.GENERAL
            else:
                parsed_category = category

            # M-7 修复: 把数据参数合并进 metadata(不覆盖用户已传字段)
            final_metadata = dict(metadata or {})
            if is_important is not None:
                final_metadata["is_important"] = is_important
            if is_crystallized is not None:
                final_metadata["is_crystallized"] = is_crystallized
            if emotion_score is not None:
                final_metadata["emotion_score"] = emotion_score

            # P-3 修复: 非法枚举 category 字符串保留到 metadata, 供 recall 按原始标签过滤
            if isinstance(category, str) and parsed_category == MemoryCategory.GENERAL and category != "general":
                final_metadata["_original_category"] = category

            # Issue #68：自动分类证据（只记推断出来的项 + 置信度/依据）。
            # 分类一旦不可复现，"库里全是 general"这类问题就再也查不出来。
            if _auto_classify_evidence is not None:
                if _auto_classify_evidence["inferred"]:
                    final_metadata["_auto_classified"] = {
                        "inferred": _auto_classify_evidence["inferred"],
                        "confidence": _auto_classify_evidence["confidence"],
                        "reasoning": _auto_classify_evidence["reasoning"],
                    }
                    self._stats["auto_classified_count"] += 1
                else:
                    # 调用方三项都显式声明 → 引擎不推断，但开关确实生效过
                    self._stats["auto_classify_declared_skipped_count"] += 1

            # 工单 012：未知 memory_type 的原始声明留痕 + 计数可见（不静默换类型）
            if _declared_memory_type is not None:
                final_metadata["_declared_memory_type"] = _declared_memory_type
                self._stats["unknown_memory_type_count"] += 1

            # P1-9 来源信任分级: 只认显式 origin 形参, metadata 不可改写（结构门控）。
            # 非法值 fail-safe 降级为 untrusted（绝不静默升权）。
            final_metadata.pop("origin", None)
            parsed_origin = MemoryOrigin.AGENT
            if origin is not None:
                if isinstance(origin, MemoryOrigin):
                    parsed_origin = origin
                elif isinstance(origin, str):
                    try:
                        parsed_origin = MemoryOrigin(origin)
                    except (ValueError, KeyError):
                        logger.warning("Invalid origin '%s', falling back to UNTRUSTED", origin)
                        parsed_origin = MemoryOrigin.UNTRUSTED

            # M-7 修复: perspective 字符串转 MemoryPerspective 枚举, 写入 Memory.perspective
            parsed_perspective = MemoryPerspective.FIRST_PERSON
            if perspective is not None:
                if isinstance(perspective, MemoryPerspective):
                    parsed_perspective = perspective
                elif isinstance(perspective, str):
                    try:
                        parsed_perspective = MemoryPerspective(perspective)
                    except (ValueError, KeyError):
                        logger.warning(
                            "Invalid perspective '%s', falling back to FIRST_PERSON",
                            perspective,
                        )

            # 结晶写入侧闭环（2026-09-08 页签契约修复）：历史实现只写
            # metadata["is_crystallized"]，而读取端（get_crystallized/to_dict）
            # 只认 lifecycle_stage == CRYSTALLIZED，导致 API 声明的固化
            # 永远不出现在结晶列表。写入时同步定 stage，两侧同源。
            if final_metadata.get("is_crystallized") is True:
                final_lifecycle_stage = LifecycleStage.CRYSTALLIZED
            else:
                final_lifecycle_stage = LifecycleStage.ACTIVE

            # 内容门（011）：作用域 + 归一化内容 + 分类维度同键 ⇒ 命中既有活跃
            # 记忆，返回其 id 并刷新 updated_at（再确认），不新增行。
            # 显式 id 是身份寻址写入（M-25 自定义 id / 恢复路径），不得被改道。
            if "id" not in kwargs:
                from neurova.collaboration.memory_scope import scope_from_metadata

                gate_key = self._gate_key(
                    self._agent_id,
                    self._eff_neuser_id(),
                    self._eff_user_id(),
                    scope_from_metadata(final_metadata),
                    content,
                    parsed_category,
                    parsed_memory_type,
                    parsed_perspective,
                    parsed_origin,
                )
                hit = self._content_gate_lookup(gate_key)
                if hit is not None:
                    self._memories[hit].updated_at = datetime.datetime.now(datetime.timezone.utc)
                    self._persist_memory(self._memories[hit])
                    return hit

            # T1/HS-10：mentioned_at 缺省=写入时刻（永不被事件时间覆盖）；
            # 显式 occurred_at 优先，未传时由单源事件时间抽取器高置信抽取，
            # 低置信/模糊/无日期安全退化回 mentioned_at。
            from neurova.memory.event_time import resolvePrimaryWriteEventTime

            write_now = datetime.datetime.now(datetime.timezone.utc)
            resolved_mentioned_at = (
                _coerce_event_moment(mentioned_at) or write_now
            )
            explicit_occurred_at = _coerce_event_moment(occurred_at)
            resolved_occurred_at, event_time_meta = resolvePrimaryWriteEventTime(
                content=content,
                explicitOccurredAt=explicit_occurred_at,
                mentionedAt=resolved_mentioned_at,
                metadata=final_metadata,
            )
            if event_time_meta is not None:
                final_metadata["eventTimeConfidence"] = event_time_meta["confidence"]
                final_metadata["eventTime"] = event_time_meta

            mem = Memory(
                id=mem_id,
                content=content,
                memory_type=parsed_memory_type,
                category=parsed_category,
                temperature=temperature,
                importance=importance,
                emotion=emotion_val,
                metadata=final_metadata,
                perspective=parsed_perspective,
                origin=parsed_origin,
                lifecycle_stage=final_lifecycle_stage,
                agent_id=self._agent_id,
                neuser_id=self._eff_neuser_id(),
                user_id=self._eff_user_id(),
                shared=shared,
                share_group_ids=list(share_group_ids or []),
                created_at=write_now,
                updated_at=write_now,
                embedding=self._embeddingForNewRow(content),
                valid_from=resolveManagerSymbol(globals(), "_coerce_validity_moment")(valid_from),
                valid_until=resolveManagerSymbol(globals(), "_coerce_validity_moment")(valid_until),
                occurred_at=resolved_occurred_at,
                mentioned_at=resolved_mentioned_at,
            )
            if final_metadata.get("type") == "question_queue":
                self._persist_memory(mem)
            self._memories[mem_id] = mem
            gated_key = self._content_gate_key(mem)
            if gated_key is not None:
                self._content_index[gated_key] = mem_id
            # 召回索引统一同步（关键词倒排 + 运行期向量库；规则线索稍后补入）
            self._syncMemoryRecallIndexes(mem, keywordCues=[])
            self._stats["remember_count"] += 1
            self._stats["total_memories"] = len(self._memories)

            # 持久化到 SQLite（跨重启保留）
            if final_metadata.get("type") != "question_queue":
                self._persist_memory(mem)
            # T2 溯源接线（2026-12-15）：新写入落一条来源行（普通写入不存原文）
            self._recordProvenance(mem)

            # 自动情感标注（如果 content 包含情感关键词）
            if self._emotion_module and not emotion and auto_analyze_emotion:
                try:
                    emotion_state = self._emotion_module.analyze_text_emotion(content)
                    if emotion_state and emotion_state.primary_emotion.value != "neutral":
                        self._emotion_module.set_emotion(mem_id, emotion_state)
                        mem.emotion = emotion_state.primary_emotion
                except Exception as e:
                    # BUG-9 修复: 原代码静默吞掉情感分析异常, 改为 warning 记录
                    logger.warning("自动情感标注失败（记忆 %s）: %s", mem_id, e)

            # 联想线索（TM-2a，批 A）：由行上已有的结构化标签派生，零模型调用。
            # 情感标注在上方已完成，这里才拿得到 mem.emotion——顺序有依赖，别上提。
            self._attachRuleAssociationCues(mem)

            # 发射事件
            self._publishMemoryEvent(
                MemoryEventName.MEMORY_CREATED,
                {"memory_id": mem_id, "content": content, "category": category},
            )

            # NEURON: 提取依赖关系到依赖图谱
            self._extract_dependency_async(mem_id, content, metadata)

            # C1（超越计划批次三）：写入咽喉的增量巩固定级——确定性 triage
            # 落 metadata._triage，sleep_induction 选材只吃 change_or_new
            # 篮子。fail-soft：定级失败不阻断写入主链。
            try:
                from neurova.cognitive_layers.memory_layer.consolidation_triage import (
                    recordTriage,
                    triageMemory,
                )

                recordTriage(self, mem, triageMemory(self, mem))
            except Exception:  # noqa: BLE001 - 定级失败不阻断写入
                logger.debug("增量巩固 triage 失败（写入不阻断）: %s", mem_id)

            # HS-07：写入钩子——同作用域内同主题观察态产物/常驻答案标 stale
            # （只标不删、零 LLM）；fail-soft：标记失败不阻断写入主链。
            try:
                from neurova.cognitive_layers.memory_layer.freshness import (
                    markFreshnessForNewMemory,
                )

                markFreshnessForNewMemory(self, mem)
            except Exception:  # noqa: BLE001 - 新鲜度标记失败不阻断写入
                logger.debug("记忆新鲜度标记失败（写入不阻断）: %s", mem_id)

            # HS-17：写入操作记录（typed outcome；评测只读播种不写）
            if getattr(self, "_hit_writeback", True):
                recordMemoryOperation(
                    OPERATION_WRITE, OUTCOME_OK, reason="stored",
                    durationMs=(_time.perf_counter() - _opStart) * 1000.0,
                    scope=writeScope,
                )
            return mem_id

    #: M3：后续记忆里出现“预测时间 + 冲突信号”才记一次 hit；没有信号不猜 miss。
    _FORESIGHT_CONFLICT_WORDS = (
        "没空", "有事", "冲突", "不方便", "取消", "改期",
    )

    def _verifyForesightAgainst(self, mem: "Memory") -> int:
        """用新写入的记忆验证本作用域内未验证的 foresight（只记正向命中）。

        返回本次验证的线索数。失败 fail-soft：验证不阻断记忆写入。
        """
        store = self._associationCues
        if store is None:
            return 0
        content = str(mem.content or "")
        if not any(word in content for word in self._FORESIGHT_CONFLICT_WORDS):
            return 0
        verified = 0
        try:
            scope = (mem.neuser_id, mem.user_id)
            for cue in store.pendingForesightCues(scope):
                if cue.get("memory_id") == mem.id:
                    continue
                predicted = str(cue.get("predicted_for") or "")
                if not predicted or predicted not in content:
                    continue
                if not any(word in content for word in self._FORESIGHT_CONFLICT_WORDS):
                    continue
                if store.verifyForesight(
                    cue["cue_id"],
                    hit=True,
                    verifiedAt=str(mem.created_at or ""),
                    scope=scope,
                ):
                    verified += 1
        except Exception as e:  # noqa: BLE001 - 验证失败不阻断记忆写入
            logger.warning("foresight 验证失败（记忆 %s）: %s", mem.id, e)
        return verified

    def _attachRuleAssociationCues(self, mem: "Memory") -> int:
        """为一条已入库的记忆派生并落**规则**联想线索，随后把它并进关键词倒排。

        三道 fail-soft（库缺失 / 派生异常 / 索引异常）一律不阻断记忆写入——与
        `P1-D6` 关键词索引维护同一口径。返回落库条数（0 表示没长线索，不是写失败）。
        """
        store = self._associationCues
        if store is None:
            return 0
        try:
            cues = self.deriveRuleAssociationCues(
                mem.content,
                memoryType=resolveManagerSymbol(globals(), "_labelValue")(mem.memory_type),
                category=resolveManagerSymbol(globals(), "_labelValue")(mem.category),
                emotion=resolveManagerSymbol(globals(), "_labelValue")(mem.emotion),
            )
            from neurova.cognitive_layers.memory_layer import association_cues

            cues.extend(association_cues.deriveForesightCues(mem.content))
            self._verifyForesightAgainst(mem)
            try:
                store.expireStaleForesightCues(
                    (str(mem.neuser_id), str(mem.user_id)),
                    now=str(mem.created_at or ""),
                )
            except Exception as e:  # noqa: BLE001 - 到期作废失败不阻断写入
                logger.debug("foresight 到期作废失败: %s", e)
            if not cues:
                return 0
            for cue in cues:
                cue["cue_source"] = "rule"
            inserted = store.replaceForMemory(
                mem.id,
                cues,
                scope=(mem.neuser_id, mem.user_id),
                createdAt=mem.created_at,
            )
        except Exception as e:  # noqa: BLE001 - 派生失败不得拖垮记忆写入
            logger.warning("规则联想线索派生失败（记忆 %s）: %s", mem.id, e)
            return 0
        if inserted:
            self._indexMemoryWithCues(mem)
            # 词法面已增量更新；向量通道是整片索引，只能作废重建
            self.invalidateAssociationCueIndex()
        return inserted

    def _indexMemoryWithCues(self, mem: "Memory") -> None:
        """把「正文词面 + 线索词面」一并写进同一份关键词倒排的**同一个 memory_id 桶**。

        刻意不新建第二份索引、不改排序公式：线索的作用只是让同一条记忆多几个可被查询
        命中的词，命中之后仍由既有 RRF（向量 0.7 / 关键词 0.3）与 origin 信任决定位次。
        """
        try:
            from neurova.cognitive_layers.memory_layer.semantic_search import (
                get_semantic_search,
            )

            cueTexts = [cue["cue_text"] for cue in self.get_associationCues(mem.id)]
            get_semantic_search().upsert_memory_index(mem.to_dict(), cues=cueTexts)
        except Exception:  # noqa: BLE001 - 索引维护失败不阻断记忆可见性
            logger.debug("线索并入关键词索引失败: %s", mem.id, exc_info=True)

    def deriveRuleAssociationCues(
        self,
        content: str,
        memoryType: Optional[str] = None,
        category: Optional[str] = None,
        emotion: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """零模型线索派生的唯一入口（确定性：同输入两次结果逐条相等）。

        `inferredCategories` 取自 `MemoryAutoClassifier.classify_category_multi_label`
        ——那是该多标签实装的**第一个真实消费者**（此前它只被分类器内部自用，
        对外入口 `remember(auto_classify=...)` 在 chat 主路恒关，见 §6-381 与研究档 D4）。
        """
        from neurova.cognitive_layers.memory_layer import association_cues

        inferred: List[str] = []
        try:
            classifier = self._auto_classifier
            if classifier is None:
                from neurova.cognitive_layers.memory_layer.auto_classifier import (
                    MemoryAutoClassifier,
                )

                classifier = MemoryAutoClassifier()
            inferred = [
                resolveManagerSymbol(globals(), "_labelValue")(label)
                for label, _score in classifier.classify_category_multi_label(content)
            ]
        except Exception as e:  # noqa: BLE001 - 分类器缺席时仍有类型/情感两层可用
            logger.debug("多标签推断缺席（线索派生降级）: %s", e)

        return association_cues.deriveRuleAssociationCues(
            content,
            memoryType=memoryType,
            category=category,
            inferredCategories=inferred,
            emotion=emotion,
        )

    async def generateModelAssociationCues(
        self,
        client: Any = None,
        batchRows: Optional[int] = None,
        timeoutSeconds: Optional[float] = None,
        windowRows: Optional[int] = None,
    ) -> Dict[str, Any]:
        """丙档生成器入口：把「问过但还没线索」的记忆整轮过一遍模型。

        - 待处理面 = agent 全量行 − 已记尝试 − 已有 model 线索。
          用**内存里的行**组 pending（行 id 已由 `_row_to_memory` 剥过作用域前缀），
          不在这里重读 `memories` 表——那是第二份 id 语义，M-25 那套前缀规则会在这层踩坑。
        - `client is None` / 关断 / 无库：各自一个可读数，不抛错、不写库。
        - 冷启动预算（票一·乙）：待处理面按 `temperature DESC, created_at DESC` 取舍，
          每窗口最多 `windowRows` 行（默认 `COLD_START_WINDOW_ROWS`＝500）。稳态待处理面
          ≈ 每轮 2 行 × 10 轮触发间隔＝20 行，永远够不到该预算 ⇒ **它不是把丙档收回去的
          隐式上限**，只对历史首次清扫生效；被截断的行数进 `deferred` 读数，不静默。
        - 只加分不重排：新线索落库后作废向量通道索引并把词面并进倒排，
          消费口仍是批 A/C-1 那两条，不新增第三处。
        """
        from neurova.cognitive_layers.memory_layer import association_cue_generation as cueGen

        readout: Dict[str, Any] = {
            "scanned": 0,
            "calls": 0,
            "written": 0,
            "droppedGeneric": 0,
            "failed": 0,
            "timedOut": 0,
            "errors": [],
            "skippedNoClient": 0,
            "skippedOff": 0,
            "skippedNoStore": 0,
            "deferred": 0,
        }
        if client is None:
            readout["skippedNoClient"] = 1
            return readout
        if not cueGen.modelGenerationEnabled():
            readout["skippedOff"] = 1
            return readout
        store = self._associationCues
        if store is None:
            readout["skippedNoStore"] = 1
            return readout

        with self._lock:
            attempted = store.attemptedMemoryIds()
            covered = store.memoryIdsWithSource("model")
            pending = [
                mem
                for mem in self._agent_memories()
                if mem.id not in attempted and mem.id not in covered
            ]
            # 冷启动预算（票一·乙）：**先按温度、再按新近取舍**，不是按插入序——
            # 预算一旦生效，被推后的应当是最不该被记住的那批。
            # 次键必须显式：同温度的行若只按温度排，Python 稳定排序会退回插入序，
            # 「按新近优先」就成了注释里的愿望。
            window = int(windowRows or cueGen.COLD_START_WINDOW_ROWS)
            pending.sort(key=lambda m: (float(m.temperature), str(m.created_at or ""), m.id),
                         reverse=True)
            deferred = max(0, len(pending) - window)
            pending = pending[:window]
            readout["deferred"] = deferred
            pendingRows = [
                {
                    "index": index,
                    "memory_id": mem.id,
                    "content": mem.content,
                    "scope": (mem.neuser_id, mem.user_id),
                    "created_at": mem.created_at,
                }
                for index, mem in enumerate(pending)
            ]
            byMemoryId = {row["memory_id"]: row for row in pendingRows}

        if not pendingRows:
            return readout

        writtenIds: List[str] = []

        def _write(memoryId: str, cues: List[Dict[str, Any]]) -> int:
            row = byMemoryId.get(memoryId)
            if row is None:  # 模型回指了不存在的序号——不认领，交由过滤层计数
                return 0
            inserted = store.replaceForMemory(
                memoryId, cues, scope=row["scope"], createdAt=row["created_at"]
            )
            if inserted:
                writtenIds.append(memoryId)
            return inserted

        def _recordAttempt(memoryId: str, cuesWritten: int) -> None:
            # 时间戳与 `memories.created_at` 同口径（UTC ISO）；本模块顶层是
            # `import datetime`，所以这里走 `datetime.datetime.*`，不另起本地时间。
            store.recordAttempt(
                memoryId,
                cuesWritten,
                "cued" if cuesWritten else "empty",
                at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
            )

        result = await cueGen.runGeneration(
            pendingRows,
            client,
            _write,
            _recordAttempt,
            batchRows=batchRows or cueGen.BATCH_ROWS,
            timeoutSeconds=timeoutSeconds or cueGen.TIMEOUT_SECONDS,
        )
        result.update(
            {key: readout[key] for key in ("skippedNoClient", "skippedOff", "skippedNoStore")}
        )
        # 返回的是 runGeneration 那份字典——`deferred` 只写在 `readout` 里就等于没交出去
        # （预算生效了但外部看不见，正是「顺延静默」的实现形态）。
        result["deferred"] = deferred
        readout["deferred"] = deferred

        # 词面并进既有倒排（与批 A 同一消费口）+ 作废向量通道整片索引
        for memoryId in writtenIds:
            mem = self._memories.get(memoryId)
            if mem is not None:
                self._indexMemoryWithCues(mem)
        self.invalidateAssociationCueIndex()
        return result

    def get_associationCues(self, memory_id: str) -> List[Dict[str, Any]]:
        """按当前生效作用域取一条记忆的联想线索（跨作用域取不到——是门不是排序）。"""
        store = self._associationCues
        if store is None:
            return []
        try:
            return store.listForMemory(
                memory_id, scope=(self._eff_neuser_id(), self._eff_user_id())
            )
        except Exception as e:  # noqa: BLE001
            logger.debug("读取联想线索失败（记忆 %s）: %s", memory_id, e)
            return []

    def refresh_associationCues(self, memory_id: str) -> int:
        """重派生一条记忆的线索（幂等：同 norm_key 不二次入库）。"""
        mem = self._memories.get(memory_id)
        if mem is None:
            return 0
        return self._attachRuleAssociationCues(mem)

    def associationCueTexts(self) -> Dict[str, List[str]]:
        """整作用域的 `memory_id → [线索文本]`，供关键词索引全量重建取用。

        图还没装载过时现取一次（重启后、或本进程第一次走到重建分支）——
        取空不报错：没有线索只是回到改造前的可达性。
        """
        if not self._cueTextsByMemory and self._associationCues is not None:
            self._loadAssociationCueIndex()
        return self._cueTextsByMemory

    def associationCueAttemptedFor(self, memory_id: str) -> bool:
        """这一行是否已被问过模型（读 v5 尝试账）。

        「问过」包含模型正当拒答（`cues_written=0`）——运维排查「这行为什么没线索」时，
        `attempted 且 cues_written=0` 与 `从未 attempted` 是两种完全不同的形状，
        混为一谈就会把「被截断推后」误读成「生成器坏了」。
        """
        store = self._associationCues
        if store is None or not memory_id:
            return False
        return memory_id in store.attemptedMemoryIds()

    def associationCueStats(self) -> Dict[str, int]:
        store = self._associationCues
        if store is None:
            return {"cues": 0, "distinctNormKeys": 0, "memoriesWithCues": 0}
        try:
            visibleIds = [
                memoryId for memoryId, memory in self._memories.items()
                if self.isOwnedByRequestScope(memory)
            ]
            return store.stats(visibleIds)
        except Exception as e:  # noqa: BLE001 - 统计面不得拖垮主统计
            logger.debug("联想线索统计读取失败: %s", e)
            return {"cues": 0, "distinctNormKeys": 0, "memoriesWithCues": 0}

    def invalidateAssociationCueIndex(self) -> None:
        """线索变更后作废向量通道索引（下次查询按当前作用域重建）。"""
        if self._cueChannel is not None:
            self._cueChannel.invalidate()

    def associationCueChannelStats(self) -> Dict[str, int]:
        if self._cueChannel is None:
            return {"fired": 0, "injected": 0, "indexed": 0, "skippedOff": 0}
        return self._cueChannel.stats()

    def associationCueChannelCandidates(self) -> List[str]:
        """当前作用域下通道索引里出现过的记忆 id——作用域门的可视化出口。"""
        if self._cueChannel is None:
            return []
        try:
            return self._cueChannel.candidateMemoryIds()
        except Exception as e:  # noqa: BLE001 - 通道建不起来只影响联想加分，不影响既有召回
            logger.debug("联想通道候选读取失败: %s", e)
            return []

    def associationCueIndexCapacity(self) -> int:
        from neurova.cognitive_layers.memory_layer.association_cue_index import (
            CUE_INDEX_MAX_ENTRIES,
        )

        if self._cueChannel is None:
            return CUE_INDEX_MAX_ENTRIES
        return self._cueChannel.capacity()

    def _extract_dependency_async(
        self, memory_id: str, content: str, metadata: Optional[Dict[str, Any]]
    ) -> None:
        """后台异步提取依赖关系（失败不影响主流程）

        BUG-8 修复: 原事件循环 API 在 Python 3.12+ 弃用,
        且异常被 debug 级吞掉。改用 threading.Thread 跑 coroutine,
        异常级别提升到 warning。

        Bug 9 修复: 改用共享 ThreadPoolExecutor 限制线程数,
        原实现每次 remember 都新建 Thread, 高频调用会创建无限线程。
        """
        try:
            from .entity_normalization import graphScope
            from .moe_dependency_extractor import MOEDependencyExtractor

            if not hasattr(self, "_dependency_extractor"):
                self._dependency_extractor = MOEDependencyExtractor()

            extractor = self._dependency_extractor
            neuser_id, user_id = self.memoryScope()
            scope = graphScope(self._agent_id, neuser_id, user_id, metadata)

            def _run_in_executor():
                import asyncio

                try:
                    asyncio.run(
                        extractor.extract_from_memory(
                            memory_id=memory_id, content=content, metadata=metadata, scope=scope,
                        )
                    )
                except Exception as exc:
                    logger.warning("依赖提取失败（不影响记忆存储）: %s", exc)

            # Bug 9 修复: 提交到共享 ThreadPoolExecutor, 由 executor 限制并发线程数
            self._dependency_executor.submit(_run_in_executor)
        except Exception as e:
            logger.warning("依赖提取初始化失败（不影响记忆存储）: %s", e)

    def ingestContentHashes(self, owner_user_id: str = "") -> set:
        """当前/指定 owner 的导入内容哈希，供只读 plan 与写入口共用。"""
        from neurova.collaboration.memory_scope import scope_from_metadata
        from neurova.memory_ingest.delta import ingestContentHash

        owner = str(owner_user_id or "").strip()
        scope_user = owner or self._eff_user_id()
        scope_neuser = owner or self._eff_neuser_id()
        with self._lock:
            return {
                ingestContentHash(
                    mem.content, scope_user, self._agent_id, scope_neuser,
                    scope_from_metadata(mem.metadata),
                )
                for mem in self._memories.values()
                if mem.agent_id == self._agent_id
                and mem.neuser_id == scope_neuser
                and mem.user_id == scope_user
                and scope_from_metadata(mem.metadata) == "direct"
            }

    def import_memories(self, records, *, ingest_run_id: str,
                        owner_user_id: str = "") -> Dict[str, Any]:
        """导入专用写入口：批量单事务、保留历史时间戳、不触发运行期副作用。

        与 remember() 的分工（docs/specs/2026-09-20-external-agent-ingest-design.md §4）：
        这里不跑内容门、不喂关键词倒排、不同步 MoE 向量库、不计 remember_count——回填的
        历史不是"刚发生的经验"，重新定温或参与再确认会篡改它的时序语义。可见性不受影响：
        行同时进内存表与持久层（persist_memory_batch 单事务）。

        **属主**（Issue #81 断点②）：`owner_user_id` 是"这批历史是谁的"。缺省为空时取
        调用现场作用域（CLI 下的既有口径，单用户桌面下无感）；显式给定时两轴同定标——
        只写一轴等于让三层隔离的第二轴回落到调用现场，属主实例按作用域检索依旧看不见，
        "为他人导入"就只兑现了一半。与 F-04 同源：错在导入侧生产了"没有属主"这份状态，
        所以修在产生它的一侧（本写入口），不在读侧加兜底判断。

        **声明取代必须真的生效**：`MemoryRecord.supersedes`（源库 `supersedes_key`）
        说的是"我取代了谁"。此前它只被搬进 `metadata["supersedes"]` 就没人再读，
        旧行照旧 active、retrieval 新旧一起端出来（审计 §5.3 / B-11）。现在导入
        写这条链的闭环：按内容身份定位被取代的旧活跃行并软遗忘它，找不到就申报。

        Returns:
            `{"added": int, "skipped": int, "superseded": [memory_id], "supersede_unresolved": [声明值]}`
        """
        if not ingest_run_id:
            raise ValueError("ingest_run_id 必填（撤销按它精确删除）")
        from neurova.collaboration.memory_scope import scope_from_metadata
        from neurova.memory_ingest.delta import ingestContentHash, selectIngestRecords

        owner = str(owner_user_id or "").strip()
        scope_ne = owner or self._eff_neuser_id()
        scope_uid = owner or self._eff_user_id()
        from dataclasses import replace

        records = [
            replace(record, content=self._screenWriteContent(
                record.content, origin="memory_manager.import", owner_user_id=owner,
            ))
            for record in records
        ]
        imported: List[Memory] = []
        superseded: List[str] = []
        unresolved: List[str] = []
        with self._lock:
            existing_hashes = {
                ingestContentHash(mem.content, scope_uid, self._agent_id, scope_ne, "direct")
                for mem in self._memories.values()
                if mem.agent_id == self._agent_id
                and mem.neuser_id == scope_ne
                and mem.user_id == scope_uid
                and scope_from_metadata(mem.metadata) == "direct"
            }
            new_records, skipped_records = selectIngestRecords(
                records, existing_hashes, owner_user_id=scope_uid,
                agent_id=self._agent_id, neuser_id=scope_ne, chat_scope="direct",
            )
            skipped = len(skipped_records)
            for rec in new_records:
                mem = self._build_imported_memory(
                    rec, ingest_run_id, owner_user_id=owner_user_id)
                self._memories[mem.id] = mem
                imported.append(mem)
                declared = str(getattr(rec, "supersedes", "") or "").strip()
                if declared:
                    # 取代声明的旧行要在**本批行的作用域**里找：属主导入的取代若按调用
                    # 现场作用域去找，跨上下文导入时永远落空（声明了却"找不到目标"）。
                    retired = self._retireSuperseded(
                        declared, keepId=mem.id, scope=(scope_ne, scope_uid))
                    superseded.extend(row["memory_id"] for row in retired)
                    if retired:
                        # 撤销本批时按快照恢复旧行，不能把"软遗忘"误当成永久删除。
                        mem.metadata["superseded_restore"] = retired
                    else:
                        unresolved.append(declared)
            if imported and not self.persist_memory_batch(imported):
                self._restoreSuperseded(imported)
                for mem in imported:
                    self._memories.pop(mem.id, None)
                self._stats["total_memories"] = len(self._memories)
                raise OSError(
                    f"导入记忆未落盘（run_id={ingest_run_id}）：拒绝把仅存在内存中的批次当成功")
            self._stats["total_memories"] = len(self._memories)
        if unresolved:
            self._stats["supersede_unresolved_count"] = (
                self._stats.get("supersede_unresolved_count", 0) + len(unresolved))
            logger.warning("导入声明取代 %s 条，其中 %s 条在库里找不到被取代的旧记忆: %s",
                           len(superseded) + len(unresolved), len(unresolved), unresolved)
        return {"added": len(imported), "skipped": skipped,
                "superseded": superseded, "supersede_unresolved": unresolved}

    def _retireSuperseded(self, declared: str, keepId: str,
                          scope: Optional[Tuple[str, str]] = None) -> List[Dict[str, str]]:
        """把声明被取代的旧活跃行软遗忘；返回可撤销快照。

        定位口径复用内容身份（`normalized_key`，与内容门同一把键）：声明值可能是旧行
        的原文，也可能是旧行的 identity_key——两种都按"同一份内容身份"认，不另立匹配规则。
        只动本作用域、只动仍活跃的行；快照让同批 undo 恢复原生命周期。

        `scope` 缺省取调用现场三元组；导入路径显式传**本批行**的作用域（属主给定的
        情况下它与调用现场不是同一个上下文）。
        """
        from neurova.core.content_identity import normalized_key

        wanted = normalized_key(declared)
        if not wanted:
            return []
        scope_ne, scope_uid = scope or (self._eff_neuser_id(), self._eff_user_id())
        retired: List[Dict[str, str]] = []
        # P2 §3.3-1（M-06 口径）：扫描快照持锁（循环内只改记忆对象不动字典）
        with self._lock:
            scan = list(self._memories.values())
        for mem in scan:
            if mem.id == keepId or mem.agent_id != self._agent_id:
                continue
            if mem.neuser_id != scope_ne or mem.user_id != scope_uid:
                continue
            if mem.lifecycle_stage == LifecycleStage.FORGOTTEN:
                continue
            identity = str((mem.metadata or {}).get("ingest", {}).get("identity_key") or "")
            if normalized_key(mem.content) != wanted and normalized_key(identity) != wanted:
                continue
            retired.append({"memory_id": mem.id, "lifecycle_stage": mem.lifecycle_stage.value})
            mem.lifecycle_stage = LifecycleStage.FORGOTTEN
            mem.metadata = dict(mem.metadata or {})
            mem.metadata["superseded_by_ingest"] = keepId
            self._persist_memory(mem)
            # HS-07：导入取代软遗忘 → 同作用域产物新鲜度级联
            try:
                from neurova.cognitive_layers.memory_layer.freshness import (
                    freshnessScopeOfMemory,
                    markFreshnessForRemovedSource,
                )

                markFreshnessForRemovedSource(
                    self, mem.id,
                    scope=freshnessScopeOfMemory(self, mem),
                    reason="superseded",
                )
            except Exception:  # noqa: BLE001 - 级联失败不阻断导入
                logger.debug("导入取代新鲜度级联失败 mem=%s", mem.id, exc_info=True)
        return retired

    def _restoreSuperseded(self, imported: List[Memory]) -> None:
        """按导入行自带快照恢复被本批软遗忘的旧记忆（undo/持久化失败补偿共用）。"""
        for mem in imported:
            rows = (mem.metadata or {}).get("superseded_restore") or []
            for row in rows:
                old = self._memories.get(str(row.get("memory_id") or ""))
                if old is None:
                    continue
                try:
                    old.lifecycle_stage = LifecycleStage(str(row.get("lifecycle_stage")))
                except ValueError:
                    continue
                metadata = dict(old.metadata or {})
                if metadata.get("superseded_by_ingest") == mem.id:
                    metadata.pop("superseded_by_ingest", None)
                old.metadata = metadata
                self._persist_memory(old)

    def _build_imported_memory(self, rec, ingest_run_id: str,
                               owner_user_id: str = "") -> "Memory":
        """把 MemoryRecord 翻成 Memory：枚举与时间戳解析口径与 remember 一致。

        `owner_user_id` 非空时账号轴与用户轴同定标；空则取完整现场作用域。
        """
        from neurova.memory_ingest.delta import ingestContentHash

        owner = str(owner_user_id or "").strip()
        scopeNeuser = owner or self._eff_neuser_id()
        content_hash = ingestContentHash(
            rec.content, owner or self._eff_user_id(), self._agent_id,
            scopeNeuser, "direct",
        )
        memory_type = MemoryType.SEMANTIC
        declared_type = None
        try:
            memory_type = MemoryType(rec.memory_type)
        except (ValueError, KeyError):
            declared_type = rec.memory_type          # 工单 012 口径：未知类型留痕不静默换
            self._stats["unknown_memory_type_count"] = (
                self._stats.get("unknown_memory_type_count", 0) + 1)
        category = MemoryCategory.GENERAL
        original_category = None
        try:
            category = MemoryCategory(rec.category)
        except (ValueError, KeyError):
            original_category = rec.category
        try:
            origin = MemoryOrigin(rec.origin)
        except (ValueError, KeyError):
            logger.warning("导入记忆 origin 非法 '%s'，fail-safe 降为 UNTRUSTED", rec.origin)
            origin = MemoryOrigin.UNTRUSTED
        created_at = resolveManagerSymbol(globals(), "_parse_import_ts")(rec.ts)
        metadata: Dict[str, Any] = {
            "ingest_run_id": ingest_run_id,
            "ingest": {"identity_key": rec.identity_key, "source_ref": rec.source_ref,
                       "content_hash": content_hash},
        }
        if rec.tags:
            metadata["tags"] = list(rec.tags)
        if declared_type is not None:
            metadata["_declared_memory_type"] = declared_type
        if original_category is not None:
            metadata["_original_category"] = original_category
        if rec.supersedes:
            metadata["supersedes"] = rec.supersedes
        return Memory(
            id=resolveManagerSymbol(globals(), "_ingest_memory_id")(
                f"{rec.identity_key}:{content_hash}", owner or self._eff_user_id()
            ),
            content=rec.content,
            memory_type=memory_type,
            category=category,
            temperature=float(rec.temperature),
            importance=float(rec.importance),
            origin=origin,
            lifecycle_stage=LifecycleStage.ACTIVE,
            metadata=metadata,
            agent_id=self._agent_id,
            neuser_id=scopeNeuser,
            user_id=owner or self._eff_user_id(),
            created_at=created_at,
            updated_at=created_at,
            # 事件时刻与获知时刻是两个时刻：created_at 记源侧历史时刻（照原样保留），
            # last_accessed_at 记系统获知时刻（本次导入）。缺了它，衰减周期会把
            # "刚导入"读成"闲置了半年"——days_idle 取 last_accessed_at or created_at，
            # 半年回填的历史会被直接判成 ARCHIVED/FORGOTTEN。在产生该状态的这一侧定标，
            # 不去改衰减消费方（消费方按"距今多久没被访问"算，语义本就正确）。
            last_accessed_at=datetime.datetime.now(datetime.timezone.utc),
            embedding=self._embeddingForNewRow(rec.content),
        )

    def delete_ingested_memories(self, ingest_run_id: str) -> int:
        """按导入批次精确撤销（设计 §6：回滚靠标签，不靠快照）。

        删盘按**行自带**三元组（导入行记着它是谁的历史），不按调用现场的生效作用域——
        批次标签本身就是授权凭据，而 CLI 撤销永远跑在实例默认作用域，二者不是同一上下文。
        倒排索引与运行期向量库同 forget 口径一并摘除：只删内存与盘、不摘索引，
        会让已撤销的条子在召回链路里留一份指向不存在记忆的残留文档。
        """
        removed = 0
        with self._lock:
            for mem_id, mem in list(self._memories.items()):
                if (mem.metadata or {}).get("ingest_run_id") != ingest_run_id:
                    continue
                self._restoreSuperseded([mem])
                del self._memories[mem_id]
                self._delete_persisted_memory(
                    mem_id, (mem.agent_id, mem.neuser_id, mem.user_id))
                self._drop_from_recall_indexes(mem_id)
                removed += 1
            self._stats["total_memories"] = len(self._memories)
        return removed

    def _drop_from_recall_indexes(self, memory_id: str) -> None:
        """把一条记忆从全部召回索引摘掉（与 forget 的硬删同一口径）。"""
        self._syncMemoryRecallIndexes(memoryId=memory_id, removed=True)

    def update_memory(self, memory_id: str, *, agent_wide: bool = False, **kwargs) -> bool:
        """更新记忆

        审计修复补齐（P1-6 同规则）：`get_memory`/`forget` 早在 2026-08-30 就加了归属
        校验，本方法漏了——同一个 manager 实例按 agent 持有**全部用户**的记忆，
        知道 id 就能改内容（取证见 audit-reports/memory-isolation-2026-10-05.md 图证
        [2]/[3]）。现与兄弟方法同规则：第 1 层 agent 恒校验，第 2、3 层 neuser/user
        默认校验，`agent_wide=True` 是既有的管理页/系统作业口径。
        """
        # Bug 5 修复：加 RLock 保护，避免并发 forget 导致 _memories.get 返回 None 后继续操作
        with self._lock:
            mem = self._memories.get(memory_id)
            if not mem:
                return False
            if not self.isOwnedByRequestScope(mem, agent_wide):
                logger.warning(
                    "拒绝越权更新记忆: id=%s 归属(%s,%s,%s) 请求作用域(%s,%s,%s) agent_wide=%s",
                    memory_id, mem.agent_id, mem.neuser_id, mem.user_id,
                    self._agent_id, self._eff_neuser_id(), self._eff_user_id(), agent_wide,
                )
                return False
            if isinstance(kwargs.get("metadata"), dict):
                from neurova.memory_admission import sanitizeMemoryMetadata

                kwargs["metadata"] = sanitizeMemoryMetadata(
                    kwargs["metadata"], origin="memory_manager.update.metadata",
                )
            # 内容门索引跟随（011）：门键只由内容 + 阶段决定，故只在这两类字段
            # 被改写时同步，并在改动发生**前**取旧键。
            gate_follows = "content" in kwargs or "lifecycle_stage" in kwargs
            gate_old_key = self._content_gate_key(mem) if gate_follows else None
            if (mem.metadata or {}).get("type") == "question_queue":
                from copy import deepcopy

                mem = deepcopy(mem)
            if "content" in kwargs:
                kwargs["content"] = self._screenWriteContent(
                    str(kwargs["content"] or ""), origin="memory_manager.update",
                    metadata={**(mem.metadata or {}), **(kwargs.get("metadata") or {})},
                )
                # 内容变更走唯一入口：行 + 持久层 + 倒排 + 召回向量库 + 线索一起跟
                self._applyContentChange(mem, str(kwargs["content"] or ""))
            if "temperature" in kwargs:
                mem.temperature = kwargs["temperature"]
            if "importance" in kwargs:
                mem.importance = kwargs["importance"]
            if "category" in kwargs:
                # M-17 修复: 枚举解析无兜底 → 非法值 API 500。
                # 对齐 remember (:731-741) 的既有兜底模式: warning + 回落默认。
                cat_val = kwargs["category"]
                if isinstance(cat_val, str):
                    try:
                        mem.category = MemoryCategory(cat_val)
                    except (ValueError, KeyError):
                        logger.warning(
                            "Invalid category '%s' on update, falling back to GENERAL", cat_val
                        )
                        mem.category = MemoryCategory.GENERAL
                elif isinstance(cat_val, MemoryCategory):
                    mem.category = cat_val
            if "metadata" in kwargs and isinstance(kwargs["metadata"], dict):
                # 2026-09-07 修复（audit SUB-P1-15）：状态流转（如反思日志
                # applied/validated）需要更新 metadata，否则重启后回退旧状态
                merged = dict(mem.metadata or {})
                merged.update(kwargs["metadata"])
                mem.metadata = merged
            if "lifecycle_stage" in kwargs:
                stage_val = kwargs["lifecycle_stage"]
                if isinstance(stage_val, str):
                    # M-17 修复: 非法字符串 warning + 回落 ACTIVE（原直接抛 ValueError）
                    try:
                        mem.lifecycle_stage = LifecycleStage(stage_val)
                    except (ValueError, KeyError):
                        logger.warning(
                            "Invalid lifecycle_stage '%s' on update, falling back to ACTIVE",
                            stage_val,
                        )
                        mem.lifecycle_stage = LifecycleStage.ACTIVE
                elif isinstance(stage_val, LifecycleStage):
                    mem.lifecycle_stage = stage_val
            # P1-10 残留实装：共享面更新（shared＝旧模式全员可见；
            # share_group_ids＝读者组交集可见，由唯一仲裁器裁决）
            if "shared" in kwargs:
                mem.shared = bool(kwargs["shared"])
            if "share_group_ids" in kwargs:
                mem.share_group_ids = list(kwargs["share_group_ids"] or [])
            mem.updated_at = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
            self._persist_memory(mem)  # 更新持久化
            self._memories[memory_id] = mem
            if gate_follows:
                self._sync_content_index(mem, gate_old_key)
        # 事件投递在锁外执行，避免持锁调用 handler 导致递归死锁
        self._publishMemoryEvent(
            MemoryEventName.MEMORY_UPDATED,
            {"memory_id": memory_id},
        )
        return True

    def force_write(self, content: Optional[str] = None, **kwargs) -> Any:
        """强制写入

        P-1 修复: 支持两种语义
        - 传入 content: 立即 remember 并返回 memory_id（str）— 测试期望的契约
        - 不传 content: 刷新待写缓冲区返回写入数量（int）— 保留旧语义
        """
        if content is not None:
            return self.remember(content, **kwargs)
        return self.flush_buffer()

    def add_memory(self, content: str, **kwargs) -> str:
        """添加记忆（remember 的别名, P-1 修复契约补全）

        Args:
            content: 记忆内容
            **kwargs: 透传给 remember 的参数（category/memory_type/emotion 等）
        """
        return self.remember(content, **kwargs)

    def remember_with_trace(
        self, content: str, trace: Optional[Dict[str, Any]] = None, **kwargs
    ) -> str:
        """带痕迹地记住（P-1 修复: trace 可选, 默认空 dict）

        Args:
            content: 记忆内容
            trace: 痕迹数据（可选, 默认空 dict; 透传到 metadata.trace 便于后续追踪）
            **kwargs: 透传给 remember 的参数
        """
        if trace is None:
            trace = {}
        merged_metadata = dict(kwargs.pop("metadata", {}) or {})
        if trace:
            merged_metadata["trace"] = trace
        return self.remember(content, metadata=merged_metadata, **kwargs)

    def _ensure_auto_classifier(self):
        """懒加载唯一分类引擎（Issue #68：此前 `self._auto_classifier` 建好就没人读，
        真正的规则却有两份——引擎私有枚举 + ClassifierModule 的 6 个硬编码桶）。
        现在两个入口都走它。"""
        if self._auto_classifier is None:
            from neurova.cognitive_layers.memory_layer.auto_classifier import (
                MemoryAutoClassifier,
            )

            self._auto_classifier = MemoryAutoClassifier()
            logger.info("MemoryAutoClassifier lazily initialized")
        return self._auto_classifier

    def _ensure_classifier_module(self):
        """懒加载 ClassifierModule（分类缓存 / 标签面；推断已委托唯一引擎）"""
        if self._classifier_module is None:
            from neurova.cognitive_layers.memory_layer.modules.classifier_module import ClassifierModule

            self._classifier_module = ClassifierModule()
            self._classifier_module.init()
            logger.info("ClassifierModule lazily initialized")
        return self._classifier_module

    def classify_memory(
        self, content: str, context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """分类记忆内容（只推断，不落库）

        返回契约（API `/api/v1/memory/classify` 的 ClassifyMemoryResponse 逐字段
        对齐）：`category` / `type` / `perspective` 是**字符串值**，各自带
        `*_confidence`；另有 `categories`（多标签候选，含最佳）与 `tags`。

        历史坑（Issue #68）：本方法的返回被 API 端点当成
        `result["category"][0]`（以为值是 `(枚举, 置信度)` 元组），而实际返回是
        `{"memory_id","categories","tags"}` ⇒ 端点恒 500。现把契约写死在这里，
        端点只做透传。

        Args:
            content: 记忆内容
            context: 可选分类上下文（透传引擎 metadata，如 {"emotion": "joy"}）
        """
        engine = self._ensure_auto_classifier()
        result = engine.classify(content, context)
        module = self._ensure_classifier_module()
        # 使用内容哈希作为临时 memory_id
        memory_id = f"cls_{abs(hash(content)) % (10 ** 8)}"
        categories = module.classify(memory_id=memory_id, content=content, metadata=context)
        tags = module.extract_tags(memory_id=memory_id, content=content)
        details = result["details"]
        return {
            "memory_id": memory_id,
            "categories": categories,
            "tags": tags,
            "category": result["category"].value,
            "category_confidence": float(details["category_confidence"]),
            "type": result["memory_type"].value,
            "type_confidence": float(details["type_confidence"]),
            "perspective": result["perspective"].value,
            "perspective_confidence": float(details["perspective_confidence"]),
            "emotion": result["emotion"].value,
            "is_important": bool(result["is_important"]),
            "is_crystallized": bool(result["is_crystallized"]),
            "confidence": float(result["confidence"]),
            "reasoning": result["reasoning"],
        }

    def _infer_and_apply_classification(
        self,
        content: str,
        category: Any,
        memory_type: Any,
        perspective: Any,
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """推断并回填"未声明"的分类维度（`remember(auto_classify=True)` 用）。

        只补未声明项：调用方显式传了就原样保留并记进 `declared`——写入侧最了解
        自己那条记忆是什么，自动分类不该覆盖它。引擎异常不阻断写入（记忆内容比
        分类标签重要），异常路径返回空推断并把原因记进 reasoning。

        Returns:
            {"values": {category/memory_type/perspective}, "inferred": [...],
             "declared": [...], "confidence": float, "reasoning": str}
        """
        declared = {
            "category": category is not None,
            "memory_type": memory_type is not None,
            "perspective": perspective is not None,
        }
        values = {"category": category, "memory_type": memory_type, "perspective": perspective}
        if all(declared.values()) or not (content or "").strip():
            return {
                "values": values,
                "inferred": [],
                "declared": [k for k, v in declared.items() if v],
                "confidence": 0.0,
                "reasoning": "三项均已声明" if all(declared.values()) else "内容为空",
            }

        try:
            result = self._ensure_auto_classifier().classify(content, context)
        except Exception as exc:  # noqa: BLE001 - 分类失败不得丢用户内容
            logger.warning("自动分类失败（按未声明项回落默认值）: %s", exc)
            return {
                "values": values,
                "inferred": [],
                "declared": [k for k, v in declared.items() if v],
                "confidence": 0.0,
                "reasoning": f"分类引擎异常: {exc}",
            }

        inferred = []
        if not declared["category"]:
            values["category"] = result["category"].value
            inferred.append("category")
        if not declared["memory_type"]:
            values["memory_type"] = result["memory_type"].value
            inferred.append("memory_type")
        if not declared["perspective"]:
            values["perspective"] = result["perspective"].value
            inferred.append("perspective")

        return {
            "values": values,
            "inferred": inferred,
            "declared": [k for k, v in declared.items() if v],
            "confidence": float(result["confidence"]),
            "reasoning": result["reasoning"],
        }

    def classify_and_remember(self, content: str, **kwargs) -> str:
        """分类并记忆（一站式：分类结果真的落到记忆行）

        Issue #68：原实现把分类类别只塞进 `kwargs["tags"]`，而 `remember()` 的
        kwargs 并不接收 `tags` ⇒ 分类结果照样丢。现改为**直接落分类维度**：
        auto_classify 交给 `remember` 的推断分支（显式项仍优先），并把多标签
        候选写进 `metadata["categories"]` 保留"可能属于多类"的信息。
        """
        try:
            cls = self.classify_memory(content, kwargs.get("classification_context"))
        except Exception as e:  # noqa: BLE001
            logger.warning("classify_and_remember 分类失败，仅记忆原文: %s", e)
            cls = None

        if isinstance(cls, dict):
            kwargs.setdefault("auto_classify", True)
            metadata = dict(kwargs.get("metadata") or {})
            metadata.setdefault("categories", list(cls.get("categories") or []))
            if cls.get("categories"):
                metadata.setdefault("_auto_classified", {
                    "inferred": ["category"],
                    "confidence": cls.get("category_confidence", 0.0),
                    "reasoning": cls.get("reasoning", ""),
                })
            kwargs["metadata"] = metadata
        return self.remember(content, **kwargs)
