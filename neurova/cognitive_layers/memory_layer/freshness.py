# -*- coding: utf-8 -*-
"""巩固产物新鲜度、失效级联与源存活（HS-07）——升级计划波 1 收官单点。

职责（全部在作用域隔离内，只标不删、零模型调用）：
- **写入钩子** ``markFreshnessForNewMemory``：remember 成功后，同作用域内 evidence /
  basedOn 未包含新行、且关键词重叠 ≥ 阈值的观察态实体（schema/core_schema）与常驻
  答案 → 标 ``stale=true / staleSince / staleReason="newEvidence" / staleSource``；
- **失效级联** ``markFreshnessForRemovedSource``：forget（软删/硬删）与 S16 supersede /
  合并失效 / 导入取代等源移除点 → 部分依据仍存活标 ``stale``，全部依据失效标
  ``invalid=true / needsRecompute=true``（排队待下次归纳/刷新重算）；血缘直接复用
  既有 evidence / based_on，不另建一套；
- **读面消费**：``freshnessInfo`` / ``freshnessHintForMetadata`` 供 observationView、
  lookupStandingAnswer、常驻答案注入与召回融合层统一读取并输出显式提示（默认无标记
  零变化）；
- **源存活与并发**：``observationSourcesAlive`` 在归纳/合并批次开始前与提交前校验
  证据源仍在同作用域且未失效；``scopeWriteLock`` 提供作用域级可重入写集锁；
- **门控**：``NEUROVA_MEMORY_FRESHNESS`` 默认 on（显式 0/false/off/no/disabled 关闭，
  关闭时写入不标记、读面不加提示）。

与既有模块关系：契约字段（evidence/basedOn/scope）单源在 ``observation_contract``；
常驻答案表与结构化正文单源在 ``standing_answers``；本模块只做标记与读面注入，不改
产物正文证据，也不新建表。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 新鲜度总开关（默认 on；无 stale 标记时行为逐位同旧）
FRESHNESS_ENV = "NEUROVA_MEMORY_FRESHNESS"

#: HS-29 召回/注入读面通用失效与反撤回标记总开关（默认 on；0/false/off 回退旧行为）
RETRACTION_MARK_ENV = "NEUROVA_MEMORY_RETRACTION_MARK"

#: HS-29 处置模式（默认 mark 附显式受控提示；drop 按配置剔除已撤回/失效条目）
RETRACTION_ACTION_ENV = "NEUROVA_MEMORY_RETRACTION_ACTION"

#: HS-29 受控固定白名单提示（绝不拼接源记忆正文/自由文本，防源内容泄露）
RETRACTION_HINT_FORGOTTEN = "[状态提示：该记忆已遗忘或软删除，引用已失效，请勿作为当前有效事实]"
RETRACTION_HINT_SUPERSEDED = "[状态提示：该记忆已被新事实取代，引用已失效，请勿作为当前有效事实]"
RETRACTION_HINT_DELETED = "[状态提示：该记忆引用已失效，请勿作为当前有效事实]"
RETRACTION_HINT_INVALID = "[状态提示：该记忆状态已失效，待重新核验]"
RETRACTION_HINT_STALE_NEW_EVIDENCE = "[状态提示：该记忆可能已过时（存在同主题新证据），待核验]"
RETRACTION_HINT_STALE = "[状态提示：该记忆可能已过时（部分依据已失效），待核验]"
RETRACTION_HINT_CONTESTED = "[状态提示：该记忆存在未裁决冲突，请谨慎参考]"

#: 同主题判定：新写入 token 被产物文本覆盖的比例阈值与最小 token 数
FRESHNESS_OVERLAP_THRESHOLD = 0.5
FRESHNESS_MIN_TOKENS = 2

_FALSY_VALUES = frozenset({"0", "false", "off", "no", "disabled"})

STALE_HINT_NEW_EVIDENCE = "[可能已过时：检测到同主题新证据，待下次刷新]"
STALE_HINT_EVIDENCE_INVALID = "[可能已过时：部分依据记忆已失效，待下次刷新]"
INVALID_HINT = "[已失效：该产物的依据记忆已全部失效，待重新归纳]"

#: 产物/常驻答案正文级新鲜度字段（清理时一次摘净）
FRESHNESS_KEYS = (
    "stale", "staleSince", "staleReason", "staleSource",
    "invalid", "invalidSince", "invalidReason", "invalidSource",
    "needsRecompute",
)


def memoryFreshnessEnabled() -> bool:
    """新鲜度总开关：未设置默认 on，显式假值关闭。"""
    raw = os.environ.get(FRESHNESS_ENV)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _FALSY_VALUES


def clearFreshnessFields(target: Any) -> None:
    """清除 dict 上的新鲜度标记（重算/重写后调用；非 dict 安全忽略）。"""
    if not isinstance(target, dict):
        return
    for key in FRESHNESS_KEYS:
        target.pop(key, None)


def freshnessHintForMetadata(metadata: Any) -> str:
    """显式提示文案：invalid 优先于 stale；无标记返回空串。"""
    if not isinstance(metadata, dict):
        return ""
    source = metadata.get("freshness") if isinstance(metadata.get("freshness"), dict) else metadata
    if source.get("invalid"):
        return INVALID_HINT
    if source.get("stale"):
        reason = str(source.get("staleReason") or "")
        if reason == "newEvidence":
            return STALE_HINT_NEW_EVIDENCE
        return STALE_HINT_EVIDENCE_INVALID
    return ""


def freshnessInfo(metadata: Any) -> Optional[Dict[str, Any]]:
    """读面归一：从 metadata/正文读取 stale/invalid 标记；无标记返回 None。"""
    if not isinstance(metadata, dict):
        return None
    source = metadata.get("freshness") if isinstance(metadata.get("freshness"), dict) else metadata
    stale = bool(source.get("stale"))
    invalid = bool(source.get("invalid"))
    if not (stale or invalid):
        return None
    info: Dict[str, Any] = {
        "stale": stale,
        "invalid": invalid,
        "staleSince": source.get("staleSince"),
        "staleReason": source.get("staleReason"),
        "invalidSince": source.get("invalidSince"),
        "invalidReason": source.get("invalidReason"),
        "needsRecompute": bool(source.get("needsRecompute")),
    }
    info["hint"] = freshnessHintForMetadata({
        "stale": stale,
        "invalid": invalid,
        "staleReason": info.get("staleReason"),
    })
    return info


def freshnessViewFields(metadata: Any) -> Dict[str, Any]:
    """observationView 附加字段：原始标记始终如实读取，提示文案受总开关约束。"""
    raw = metadata if isinstance(metadata, dict) else {}
    info = freshnessInfo(raw)
    return {
        "stale": bool(raw.get("stale")),
        "invalid": bool(raw.get("invalid")),
        "staleSince": raw.get("staleSince"),
        "staleReason": raw.get("staleReason"),
        "invalidSince": raw.get("invalidSince"),
        "invalidReason": raw.get("invalidReason"),
        "needsRecompute": bool(raw.get("needsRecompute")),
        "freshnessHint": (info or {}).get("hint", "") if memoryFreshnessEnabled() else "",
    }


# ── 作用域级写集锁（RLock，可重入；不同作用域互不阻塞） ─────────────────────────


_SCOPE_LOCKS: Dict[Tuple[str, str, str, str], threading.RLock] = {}
_SCOPE_LOCKS_GUARD = threading.Lock()


def _normalizeScopeKey(scope: Iterable[Any]) -> Tuple[str, str, str, str]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def getScopeWriteLock(scope: Iterable[Any]) -> threading.RLock:
    """按四元作用域取同一把写集锁（单例映射，懒创建）。"""
    key = _normalizeScopeKey(scope)
    with _SCOPE_LOCKS_GUARD:
        lock = _SCOPE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SCOPE_LOCKS[key] = lock
        return lock


@contextmanager
def scopeWriteLock(scope: Iterable[Any]):
    """作用域写集锁上下文：归纳提交/新鲜度标记/级联写互斥。"""
    lock = getScopeWriteLock(scope)
    lock.acquire()
    try:
        yield lock
    finally:
        lock.release()


# ── 作用域与记忆记录读取 ──────────────────────────────────────────────────────


def _recordField(record: Any, name: str, default: Any = None) -> Any:
    if isinstance(record, dict):
        return record.get(name, default)
    return getattr(record, name, default)


def freshnessScopeOfMemory(manager: Any, memory: Any) -> Optional[Tuple[str, str, str, str]]:
    """从记忆对象/行 dict 解析四元作用域（缺字段时回查 manager 内存对象/请求作用域）。"""
    from neurova.collaboration.memory_scope import scope_from_metadata
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    if memory is None:
        return None
    meta = _recordField(memory, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
    agent = str(_recordField(memory, "agent_id", "") or "")
    neuser = str(_recordField(memory, "neuser_id", "") or "")
    user = str(_recordField(memory, "user_id", "") or "")
    if (not agent or not neuser or not user) and manager is not None:
        memId = str(_recordField(memory, "id", "") or "")
        pool = getattr(manager, "_memories", None)
        if memId and isinstance(pool, dict):
            obj = pool.get(memId)
            if obj is not None and obj is not memory:
                memory = obj
                meta = _recordField(memory, "metadata", None) or {}
                if not isinstance(meta, dict):
                    meta = {}
                agent = str(_recordField(memory, "agent_id", "") or "")
                neuser = str(_recordField(memory, "neuser_id", "") or "")
                user = str(_recordField(memory, "user_id", "") or "")
    if manager is not None:
        agent = agent or str(getattr(manager, "_agent_id", "") or "")
        if not neuser:
            effNe = getattr(manager, "_eff_neuser_id", None)
            neuser = str(effNe() if callable(effNe) else "") or ""
        if not user:
            effU = getattr(manager, "_eff_user_id", None)
            user = str(effU() if callable(effU) else "") or ""
    if not agent or not neuser or not user:
        return None
    try:
        return normalizeScope((agent, neuser, user, scope_from_metadata(meta)))
    except ValueError:
        return None


def _iterMemoryRecords(manager: Any):
    memories = getattr(manager, "_memories", None)
    if isinstance(memories, dict) and memories:
        for record in list(memories.values()):
            yield record
        return
    getter = getattr(manager, "get_all_memories", None)
    if callable(getter):
        rows = getter()
        for record in list(rows or []):
            yield record
    elif isinstance(memories, dict):
        for record in list(memories.values()):
            yield record


def _recordScope(record: Any) -> Optional[Tuple[str, str, str, str]]:
    from neurova.collaboration.memory_scope import scope_from_metadata
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    meta = _recordField(record, "metadata", None)
    if not isinstance(meta, dict):
        meta = {}
    agent = str(_recordField(record, "agent_id", "") or "")
    neuser = str(_recordField(record, "neuser_id", "") or "")
    user = str(_recordField(record, "user_id", "") or "")
    if not agent or not neuser or not user:
        return None
    try:
        return normalizeScope((agent, neuser, user, scope_from_metadata(meta)))
    except ValueError:
        return None


def _recordIsLive(record: Any) -> bool:
    stage = _recordField(record, "lifecycle_stage", "active")
    stageValue = str(getattr(stage, "value", stage) or "active").lower()
    if stageValue == "archived":
        return False
    return not retractionStatusOf(record)["retracted"]


def activeMemoryIdsInScope(manager: Any, scope: Iterable[Any]) -> set:
    """同作用域仍存活（存在且未失效）的记忆 id 集。"""
    if manager is None:
        return set()
    try:
        targetScope = _normalizeScopeKey(scope)
    except Exception:  # noqa: BLE001 - 非法作用域按空集处理
        return set()
    live: set = set()
    try:
        for record in _iterMemoryRecords(manager):
            if not _recordIsLive(record):
                continue
            if _recordScope(record) != targetScope:
                continue
            memoryId = str(_recordField(record, "id", "") or "")
            if memoryId:
                live.add(memoryId)
    except Exception as e:  # noqa: BLE001 - 读行源故障不误杀（调用方按不可判处理）
        logger.debug("新鲜度源存活扫描失败: %s", e)
        raise
    return live


def observationSourcesAlive(manager: Any, scope: Iterable[Any], evidenceIds: Iterable[Any]) -> bool:
    """校验 evidence 源全部仍在同作用域且未失效。

    manager 缺席 / 无行源可读 / 证据为空 → 视为不可判或无需判，返回 True（不误杀）；
    否则任一证据不在同作用域存活集即 False。
    """
    ids = [str(item) for item in (evidenceIds or []) if str(item or "")]
    if manager is None or not ids:
        return True
    memories = getattr(manager, "_memories", None)
    hasMemories = isinstance(memories, dict) and bool(memories)
    getter = getattr(manager, "get_all_memories", None)
    if not hasMemories and not callable(getter):
        return True
    try:
        live = activeMemoryIdsInScope(manager, scope)
    except Exception:  # noqa: BLE001 - 读源失败按不可判放行（读取主链 fail-soft）
        return True
    return all(item in live for item in ids)


# ── 同主题判定（复用神经召回词法 token 单源） ────────────────────────────────


def keywordTopicMatches(newContent: str, targetText: str) -> bool:
    """确定性同主题判定：新写入词法 token 被产物文本覆盖比例 ≥ 阈值。"""
    if not str(newContent or "").strip() or not str(targetText or "").strip():
        return False
    from neurova.cognitive_layers.memory_layer.neurova_recall import (
        _memoryLexicalOverlap,
        _memoryLexicalTokens,
    )

    if len(_memoryLexicalTokens(newContent)) < FRESHNESS_MIN_TOKENS:
        return False
    return _memoryLexicalOverlap(newContent, targetText) >= FRESHNESS_OVERLAP_THRESHOLD


def _isoNow(now: Any = None) -> str:
    if isinstance(now, datetime):
        moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc).isoformat(timespec="seconds")
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── 图观察实体写回 ────────────────────────────────────────────────────────────


def _graphOrDefault(graph: Any = None):
    if graph is not None:
        return graph
    try:
        from neurova.cognitive_layers.memory_layer.dependency_graph import (
            get_dependency_graph,
        )

        return get_dependency_graph()
    except Exception as e:  # noqa: BLE001 - 依赖图不可用只留日志
        logger.debug("新鲜度：依赖图不可用: %s", e)
        return None


def _observationEntitiesInScope(graph: Any, scope: Tuple[str, str, str, str]) -> List[Any]:
    from neurova.cognitive_layers.memory_layer.observation_contract import (
        OBSERVATION_ENTITY_TYPES,
    )

    if graph is None:
        return []
    entities = None
    lister = getattr(graph, "entitiesInScope", None)
    try:
        entities = lister(scope) if callable(lister) else list(
            (getattr(graph, "entities", None) or {}).values()
        )
    except Exception:
        entities = list((getattr(graph, "entities", None) or {}).values())
    target = _normalizeScopeKey(scope)
    out = []
    for entity in entities or []:
        if str(getattr(entity, "entity_type", "") or "") not in OBSERVATION_ENTITY_TYPES:
            continue
        try:
            if _normalizeScopeKey(getattr(entity, "scope", None)) != target:
                continue
        except Exception:
            continue
        if isinstance(getattr(entity, "metadata", None), dict):
            out.append(entity)
    return out


def _persistEntity(graph: Any, entity: Any) -> bool:
    try:
        ok = graph.add_entity(entity)
        if not ok:
            logger.warning("新鲜度标记写入依赖图失败: %s", getattr(entity, "id", ""))
        return bool(ok)
    except Exception as e:  # noqa: BLE001 - 标记落库失败不阻断主链
        logger.warning("新鲜度标记写入依赖图异常(%s): %s", getattr(entity, "id", ""), e)
        return False


# ── 写入钩子：新证据 → 同主题产物 stale ──────────────────────────────────────


def markFreshnessForNewMemory(
    manager: Any,
    memory: Any,
    *,
    graph: Any = None,
    now: Any = None,
    content: Optional[str] = None,
) -> Dict[str, int]:
    """remember 成功后调用的新鲜度钩子：只标 stale，不删产物、不调 LLM。

    返回如实计数 ``{"observationsMarked", "standingMarked"}``；门控关闭/无作用域/
    空内容时零动作。
    """
    counts = {"observationsMarked": 0, "standingMarked": 0}
    if not memoryFreshnessEnabled() or manager is None or memory is None:
        return counts
    memId = str(_recordField(memory, "id", "") or "")
    text = str(content if content is not None else (_recordField(memory, "content", "") or ""))
    if not memId or not text.strip():
        return counts
    scope = freshnessScopeOfMemory(manager, memory)
    if scope is None:
        return counts
    nowIso = _isoNow(now)
    with scopeWriteLock(scope):
        graphObj = _graphOrDefault(graph)
        if graphObj is not None:
            for entity in _observationEntitiesInScope(graphObj, scope):
                meta = getattr(entity, "metadata", None)
                evidence = [str(item) for item in (meta.get("evidence") or meta.get("evidenceIds") or [])]
                if memId in evidence:
                    continue
                targetText = f"{meta.get('pattern') or ''} {getattr(entity, 'name', '') or ''}"
                if not keywordTopicMatches(text, targetText):
                    continue
                meta["stale"] = True
                meta["staleSince"] = nowIso
                meta["staleReason"] = "newEvidence"
                meta["staleSource"] = memId
                if _persistEntity(graphObj, entity):
                    counts["observationsMarked"] += 1
        counts["standingMarked"] = _markStandingStaleForNewMemory(
            manager, scope, memId, text, nowIso,
        )
    return counts


def _standingLock(manager: Any):
    lock = getattr(manager, "_persist_db_lock", None)
    if lock is not None:
        return lock
    from neurova.cognitive_layers.memory_layer.standing_answers import _NullLock

    return _NullLock()


def _readStandingRows(conn: sqlite3.Connection, scope: Tuple[str, str, str, str]):
    return conn.execute(
        "SELECT question_signature, question, answer, based_on, structured_body, refreshed_at"
        " FROM standing_answers WHERE agent_id=? AND neuser_id=? AND user_id=?"
        " AND chat_scope=?",
        tuple(scope),
    ).fetchall()


def _standingBodyForRow(row: Any, basedOn: List[str]) -> Dict[str, Any]:
    from neurova.cognitive_layers.memory_layer.standing_answers import (
        _parseStructuredBody,
        _structuredBodyFromParts,
    )

    body = _parseStructuredBody(row[4])
    if body is not None:
        return body
    return _structuredBodyFromParts(
        str(row[1] or ""), str(row[2] or ""), basedOn, row[5] or "",
    )


def _writeStandingBodies(conn: sqlite3.Connection, scope, updates: List[Tuple[str, str]]) -> int:
    if not updates:
        return 0
    try:
        for bodyJson, sig in updates:
            conn.execute(
                "UPDATE standing_answers SET structured_body=? WHERE agent_id=? AND"
                " neuser_id=? AND user_id=? AND chat_scope=? AND question_signature=?",
                (bodyJson, scope[0], scope[1], scope[2], scope[3], sig),
            )
        conn.commit()
    except Exception as e:  # noqa: BLE001 - 标记落库失败回滚且不阻断主链
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.warning("新鲜度常驻答案标记落库失败: %s", e)
        return 0
    return len(updates)


def _parseBasedOn(raw: Any) -> List[str]:
    try:
        parsed = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _markStandingStaleForNewMemory(
    manager: Any, scope: Tuple[str, str, str, str], memId: str, text: str, nowIso: str,
) -> int:
    conn = getattr(manager, "_persist_conn", None)
    if not isinstance(conn, sqlite3.Connection):
        return 0
    with _standingLock(manager):
        try:
            rows = _readStandingRows(conn, scope)
        except sqlite3.Error as e:
            logger.debug("新鲜度常驻答案扫描失败: %s", e)
            return 0
        updates: List[Tuple[str, str]] = []
        for row in rows:
            basedOn = _parseBasedOn(row[3])
            if memId in basedOn:
                continue
            if not keywordTopicMatches(text, f"{row[1] or ''} {row[2] or ''}"):
                continue
            body = _standingBodyForRow(row, basedOn)
            if (
                body.get("stale")
                and body.get("staleReason") == "newEvidence"
                and body.get("staleSource") == memId
            ):
                continue
            body["stale"] = True
            body["staleSince"] = nowIso
            body["staleReason"] = "newEvidence"
            body["staleSource"] = memId
            updates.append((json.dumps(body, ensure_ascii=False), str(row[0])))
        return _writeStandingBodies(conn, scope, updates)


# ── 失效级联：源移除/被取代 → stale（部分） / invalid+待重算（全部） ─────────


def markFreshnessForRemovedSource(
    manager: Any,
    memoryId: str,
    *,
    scope: Optional[Iterable[Any]] = None,
    graph: Any = None,
    reason: str = "sourceRemoved",
    now: Any = None,
) -> Dict[str, int]:
    """源记忆删除/软删/世代失效后的级联标记（只标不物理删产物）。

    血缘复用既有 evidence/based_on：仍存活证据 > 0 → ``stale``（部分失效）；
    全部失效 → ``invalid`` + ``needsRecompute``（排队待重算）。
    """
    counts = {"observationsMarked": 0, "standingMarked": 0}
    if not memoryFreshnessEnabled() or manager is None or not str(memoryId or ""):
        return counts
    if scope is None:
        try:
            agent = str(getattr(manager, "_agent_id", "") or "")
            effNe = getattr(manager, "_eff_neuser_id", None)
            effU = getattr(manager, "_eff_user_id", None)
            neuser = str(effNe() if callable(effNe) else "") or ""
            user = str(effU() if callable(effU) else "") or ""
            if not agent or not neuser or not user:
                return counts
            scope = _normalizeScopeKey((agent, neuser, user, "direct"))
        except Exception:
            return counts
    else:
        try:
            scope = _normalizeScopeKey(scope)
        except Exception:
            return counts
    memId = str(memoryId)
    nowIso = _isoNow(now)
    with scopeWriteLock(scope):
        try:
            liveIds = activeMemoryIdsInScope(manager, scope)
        except Exception:  # noqa: BLE001 - 行源不可读时按"全失效"保守对待
            liveIds = set()
        graphObj = _graphOrDefault(graph)
        if graphObj is not None:
            for entity in _observationEntitiesInScope(graphObj, scope):
                meta = getattr(entity, "metadata", None)
                evidence = [str(item) for item in (meta.get("evidence") or meta.get("evidenceIds") or [])]
                if memId not in evidence:
                    continue
                remainingAlive = [item for item in evidence if item in liveIds]
                if remainingAlive:
                    meta["stale"] = True
                    meta["staleSince"] = nowIso
                    meta["staleReason"] = "evidenceInvalid"
                    meta["staleSource"] = memId
                    for key in ("invalid", "invalidSince", "invalidReason", "invalidSource", "needsRecompute"):
                        meta.pop(key, None)
                else:
                    for key in ("stale", "staleSince", "staleReason", "staleSource"):
                        meta.pop(key, None)
                    meta["invalid"] = True
                    meta["invalidSince"] = nowIso
                    meta["invalidReason"] = "evidenceInvalid"
                    meta["invalidSource"] = memId
                    meta["needsRecompute"] = True
                if _persistEntity(graphObj, entity):
                    counts["observationsMarked"] += 1
        counts["standingMarked"] = _markStandingInvalidForRemovedSource(
            manager, scope, memId, liveIds, nowIso,
        )
    return counts


def _markStandingInvalidForRemovedSource(
    manager: Any,
    scope: Tuple[str, str, str, str],
    memId: str,
    liveIds: set,
    nowIso: str,
) -> int:
    conn = getattr(manager, "_persist_conn", None)
    if not isinstance(conn, sqlite3.Connection):
        return 0
    with _standingLock(manager):
        try:
            rows = _readStandingRows(conn, scope)
        except sqlite3.Error as e:
            logger.debug("新鲜度常驻答案级联扫描失败: %s", e)
            return 0
        updates: List[Tuple[str, str]] = []
        for row in rows:
            basedOn = _parseBasedOn(row[3])
            if memId not in basedOn:
                continue
            remainingAlive = [item for item in basedOn if item in liveIds]
            body = _standingBodyForRow(row, basedOn)
            if remainingAlive:
                if (
                    body.get("stale")
                    and body.get("staleReason") == "evidenceInvalid"
                    and body.get("staleSource") == memId
                ):
                    continue
                body["stale"] = True
                body["staleSince"] = nowIso
                body["staleReason"] = "evidenceInvalid"
                body["staleSource"] = memId
                for key in ("invalid", "invalidSince", "invalidReason", "invalidSource", "needsRecompute"):
                    body.pop(key, None)
            else:
                if (
                    body.get("invalid")
                    and body.get("invalidReason") == "evidenceInvalid"
                    and body.get("invalidSource") == memId
                ):
                    continue
                for key in ("stale", "staleSince", "staleReason", "staleSource"):
                    body.pop(key, None)
                body["invalid"] = True
                body["invalidSince"] = nowIso
                body["invalidReason"] = "evidenceInvalid"
                body["invalidSource"] = memId
                body["needsRecompute"] = True
            updates.append((json.dumps(body, ensure_ascii=False), str(row[0])))
        return _writeStandingBodies(conn, scope, updates)


# ── HS-29 通用召回/注入读面失效与反撤回单源判定 ────────────────────────────────


def retractionMarkEnabled() -> bool:
    """HS-29 总开关：默认 on，显式假值（0/false/off/no/disabled）回退旧行为。"""
    raw = os.environ.get(RETRACTION_MARK_ENV)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _FALSY_VALUES


def retractionAction() -> str:
    """HS-29 处置模式：默认 mark（附受控提示）；显式 drop 时剔除已撤回/失效行。"""
    raw = str(os.environ.get(RETRACTION_ACTION_ENV, "mark") or "mark").strip().lower()
    return "drop" if raw == "drop" else "mark"


def emptyRetractionTrace(
    *,
    enabled: Optional[bool] = None,
    action: Optional[str] = None,
) -> Dict[str, Any]:
    """反撤回/失效读面 trace 空形状（编排器/注入器/检索链单源同构）。"""
    return {
        "checked": 0,
        "hits": 0,
        "retracted": 0,
        "invalid": 0,
        "stale": 0,
        "contested": 0,
        "dropped": 0,
        "enabled": retractionMarkEnabled() if enabled is None else bool(enabled),
        "action": retractionAction() if action is None else str(action),
    }


def _mergeRetractionCounts(target: Dict[str, Any], status: Dict[str, Any], *, dropped: bool = False) -> None:
    target["checked"] += 1
    if status.get("status") == "active":
        return
    target["hits"] += 1
    if status.get("retracted"):
        target["retracted"] += 1
    if status.get("invalid"):
        target["invalid"] += 1
    if status.get("stale"):
        target["stale"] += 1
    if status.get("contested"):
        target["contested"] += 1
    if dropped:
        target["dropped"] += 1


def retractionStatusOf(memory: Any) -> Dict[str, Any]:
    """单源只读判定一条记忆的撤回/取代/失效/过时状态（常驻答案与通用读面共用）。

    优先级：retracted（superseded/forgotten/deleted） > invalid > stale > contested > active。
    marker 严格取受控固定白名单文案，绝不回显源记忆正文或任意自由 metadata 字段。
    """
    meta = _recordField(memory, "metadata", None)
    metaDict = meta if isinstance(meta, dict) else {}
    topDict = memory if isinstance(memory, dict) else {}

    stageRaw = _recordField(memory, "lifecycle_stage", "") or metaDict.get("lifecycle_stage", "")
    stageValue = str(getattr(stageRaw, "value", stageRaw) or "").strip().lower()

    discipline = metaDict.get("memoryDiscipline")
    disciplineStatus = (
        str(discipline.get("status") or "").strip().lower()
        if isinstance(discipline, dict)
        else ""
    )
    recallDisciplineStatus = str(
        metaDict.get("_disciplineStatus") or topDict.get("_disciplineStatus") or ""
    ).strip().lower()
    effectiveDiscipline = disciplineStatus or recallDisciplineStatus

    retracted = False
    reason = ""
    if (
        effectiveDiscipline == "superseded"
        or metaDict.get("superseded_by_ingest")
        or metaDict.get("superseded_by")
        or metaDict.get("retracted") is True
    ):
        retracted = True
        reason = "superseded"
    elif "forgotten" in stageValue:
        retracted = True
        reason = "forgotten"
    elif (
        metaDict.get("deleted") is True
        or metaDict.get("soft_deleted") is True
        or str(metaDict.get("status") or "").lower() == "deleted"
    ):
        retracted = True
        reason = "deleted"

    freshnessSource: Dict[str, Any] = {}
    if isinstance(metaDict.get("freshness"), dict):
        freshnessSource.update(metaDict["freshness"])
    for src in (metaDict, topDict):
        for key in ("stale", "invalid", "staleReason", "invalidReason"):
            if key in src and key not in freshnessSource:
                freshnessSource[key] = src[key]
    freshness = freshnessInfo(freshnessSource) or {}
    invalid = bool(freshness.get("invalid"))
    stale = bool(freshness.get("stale"))
    staleReason = str(freshness.get("staleReason") or "")
    contested = (not retracted) and effectiveDiscipline == "contested"

    if retracted:
        status = "retracted"
        rawMarker = (
            RETRACTION_HINT_SUPERSEDED
            if reason == "superseded"
            else RETRACTION_HINT_FORGOTTEN
            if reason == "forgotten"
            else RETRACTION_HINT_DELETED
        )
    elif invalid:
        status = "invalid"
        reason = "invalid"
        rawMarker = RETRACTION_HINT_INVALID
    elif stale:
        status = "stale"
        reason = "stale_new_evidence" if staleReason == "newEvidence" else "stale"
        rawMarker = (
            RETRACTION_HINT_STALE_NEW_EVIDENCE
            if staleReason == "newEvidence"
            else RETRACTION_HINT_STALE
        )
    elif contested:
        status = "contested"
        reason = "contested"
        rawMarker = RETRACTION_HINT_CONTESTED
    else:
        status = "active"
        reason = ""
        rawMarker = ""

    return {
        "status": status,
        "retracted": retracted,
        "invalid": invalid,
        "stale": stale,
        "contested": contested,
        "reason": reason,
        "marker": rawMarker if (rawMarker and retractionMarkEnabled()) else "",
    }


def applyRetractionMarkerToLine(
    line: str,
    memory: Any,
    *,
    action: Optional[str] = None,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """向单条已渲染记忆行附加受控状态提示或按 drop 剔除；活跃行逐字节零变更。"""
    status = retractionStatusOf(memory)
    if status["status"] == "active":
        return line, None
    if not retractionMarkEnabled():
        return line, None
    effectiveAction = retractionAction() if action is None else str(action)
    if effectiveAction == "drop" and (status["retracted"] or status["invalid"]):
        return "", status
    marker = status["marker"]
    if not marker:
        return line, status
    # 幂等去重：常驻答案已自带改写/新鲜度提示或已含受控提示时不重复追加
    if marker in line or (status["status"] == "retracted" and "[引用已失效：" in line):
        return line, status
    citIdx = line.rfind(" <memory_citation ")
    if citIdx != -1:
        return f"{line[:citIdx]} {marker}{line[citIdx:]}", status
    return f"{line} {marker}", status


def applyRetractionToMemories(
    memories: Iterable[Any],
    *,
    action: Optional[str] = None,
) -> Tuple[List[Any], Dict[str, Any]]:
    """对召回/注入记忆列表执行只读反撤回标注或剔除，返回 (新列表, trace)。

    无失效/撤回或总开关关闭时原样保留全部条目且 hits=0；不原地脏改调用方字典。
    """
    enabled = retractionMarkEnabled()
    effectiveAction = retractionAction() if action is None else str(action)
    trace = emptyRetractionTrace(enabled=enabled, action=effectiveAction)
    if not memories:
        return [], trace
    out: List[Any] = []
    for mem in memories:
        if not enabled:
            trace["checked"] += 1
            out.append(mem)
            continue
        status = retractionStatusOf(mem)
        if status["status"] == "active":
            _mergeRetractionCounts(trace, status, dropped=False)
            out.append(mem)
            continue
        if effectiveAction == "drop" and (status["retracted"] or status["invalid"]):
            _mergeRetractionCounts(trace, status, dropped=True)
            continue
        _mergeRetractionCounts(trace, status, dropped=False)
        if isinstance(mem, dict):
            cloned = dict(mem)
            clonedMeta = dict(cloned.get("metadata") or {}) if isinstance(cloned.get("metadata"), dict) else {}
            clonedMeta["retraction_status"] = status["status"]
            clonedMeta["retraction_reason"] = status["reason"]
            clonedMeta["retraction_marker"] = status["marker"]
            cloned["metadata"] = clonedMeta
            out.append(cloned)
        else:
            out.append(mem)
    return out, trace

