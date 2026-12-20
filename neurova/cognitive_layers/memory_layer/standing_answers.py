# -*- coding: utf-8 -*-
"""C3：常驻答案读面（standing answer，超越计划批次三）。

经济学（对照批 mental model 形态）：对稳定问题一次合成、之后读库——
读取路径是**纯 DB read**（零检索、零 LLM），injector 命中时短路实时检索。
首版答案正文来自确定性固化（refresh 从 change_or_new 记忆固化证据清单）；
M3 起可选离线合成（门控 ``NEUROVA_STANDING_ANSWER_SYNTH`` 默认 off）——
只走睡眠窗口，读路径仍为零 LLM/零检索。

隔离（本卡最高风险，逐条落实）：
- 主键五元组 (agent_id, neuser_id, user_id, chat_scope, question_signature)——作用域
  列不全即不落行、不命中（fail-closed）；
- lookup 按当前 manager 装配的作用域取行（裁定甲通道的会话可见性不走这
  条读面）；管理员/属主的行**不自动共享**（无 shared 列，行级隔离）；
- 刷新按作用域分桶重建，桶间不互引。

门控：``NEUROVA_STANDING_ANSWERS``（默认 on）——显式 off 时 lookup 直通 None
（写入面不受门控，先落行开门即生效）；测试经 setStandingGate 显式开合。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 门控环境变量（默认 on；显式 off 关闭）
STANDING_GATE_ENV = "NEUROVA_STANDING_ANSWERS"

#: 刷新的候选行数上限（有界）
REFRESH_MAX_MEMORIES = 200

#: HS-06：每主题版本历史保留上限（环状裁剪，只留最近 N 版）
STANDING_HISTORY_LIMIT = 50

#: M3 合成门控（默认 off；与读门控分离，先观察再翻默认）
SYNTH_GATE_ENV = "NEUROVA_STANDING_ANSWER_SYNTH"

#: 合成最少证据行数（单行证据没有"合成"价值，直接确定性固化）
SYNTH_MIN_EVIDENCE = 2

#: 合成答案长度下限/上限（有界，防模型跑飞）
SYNTH_MIN_ANSWER_CHARS = 10
SYNTH_MAX_ANSWER_CHARS = 500

#: 每睡眠周期最多合成的组数（成本上限）
SYNTH_MAX_GROUPS_PER_CYCLE = 20

#: 指代/指示词（合成答案必须自包含；与 M1 写入侧同一口径的读侧闸）
_DEICTIC_TERMS = (
    "他", "她", "它", "这个", "那个", "该", "其",
    "上述", "前者", "后者", "这里", "那里",
)

#: 合成门控进程态覆盖（测试用；生产走 env）
_SYNTH_GATE_OVERRIDE: Optional[bool] = None

#: 合成计数（进程内快照；不新增指标基础设施）
_SYNTH_COUNTERS: Dict[str, int] = {
    "written": 0,
    "rejected": 0,
    "fallback": 0,
    "failed": 0,
}

#: 门控进程态覆盖（测试用；生产走 env）
_GATE_OVERRIDE: Optional[bool] = None


def setStandingGate(enabled: Optional[bool]) -> None:
    """进程态门控覆盖（测试专用；None=回落 env 判定）。"""
    global _GATE_OVERRIDE
    _GATE_OVERRIDE = enabled


def standingGateEnabled() -> bool:
    if _GATE_OVERRIDE is not None:
        return _GATE_OVERRIDE
    raw = (os.environ.get(STANDING_GATE_ENV) or "on").strip().lower()
    return raw not in ("0", "false", "off", "no")


def setSynthesisGate(enabled: Optional[bool]) -> None:
    """合成门控进程态覆盖（测试专用；None=回落 env 判定）。"""
    global _SYNTH_GATE_OVERRIDE
    _SYNTH_GATE_OVERRIDE = enabled


def standingSynthesisEnabled() -> bool:
    """M3 合成门控：默认 off；显式 1/true/yes/on 才开。"""
    if _SYNTH_GATE_OVERRIDE is not None:
        return _SYNTH_GATE_OVERRIDE
    raw = (os.environ.get(SYNTH_GATE_ENV) or "off").strip().lower()
    return raw in ("1", "true", "yes", "on")


def synthesisCounters() -> Dict[str, int]:
    """合成计数快照（测试/运维读面）。"""
    return dict(_SYNTH_COUNTERS)


def resetSynthesisCounters() -> None:
    """清零计数（测试专用）。"""
    for key in _SYNTH_COUNTERS:
        _SYNTH_COUNTERS[key] = 0


def resolveSynthesisLlmFn(
    provider: Optional[Callable[[], Any]],
) -> Optional[Callable[[str], str]]:
    """M3：从睡眠 LLM provider 解析同步合成函数（两处睡眠路径共用单源）。

    门控关/provider 缺席/桥接失败一律返回 None——调用方保留确定性基线。
    """
    if not standingSynthesisEnabled() or provider is None:
        return None
    try:
        from neurova.cognitive_layers.memory_layer.sleep_induction import buildSyncLlmFn

        return buildSyncLlmFn(provider())
    except Exception as exc:  # noqa: BLE001 - 桥接失败不阻断睡眠
        logger.warning("常驻答案合成 LLM 桥接失败（保留基线）: %s", exc)
        return None


def questionSignature(question: str) -> str:
    """问题签名（单点）：归一化空白+小写后 sha256 前 16 位。"""
    normalized = "".join((question or "").split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


# ── 主题匹配（C3 消费面）：refresh 写的 question 是 `_topicOf` 主题短语，自然问句
# 不可能逐字相等；read 侧按确定性 bigram 覆盖率找唯一最佳，歧义/低覆盖 fail-safe。
#: 最小覆盖率（查询有效 bigram 被主题短语覆盖的比例）
STANDING_MATCH_COVERAGE = 0.5
#: 一次回退匹配最多取回的同作用域候选行（有界）
STANDING_MATCH_MAX_ROWS = 200

#: 中文问句噪声短语（按长度降序剥离；只作用于查询侧，不改主题短语）
_MATCH_QUERY_NOISE = tuple(sorted((
    "请告诉我", "告诉我", "请问一下", "请问", "我想知道", "想知道",
    "是什么样子的", "是什么样的", "是怎样的", "是什么", "怎么样", "怎么",
    "如何", "有哪些", "有没有", "关于", "我的", "我们的", "一下",
    "吗", "呢", "的", "了", "啊", "吧",
), key=len, reverse=True))

_EN_MATCH_STOP = re.compile(
    r"\b(?:what|which|who|whom|whose|when|where|why|how|is|are|was|were|be|been|being|"
    r"the|a|an|my|our|your|of|for|to|in|on|at|about|please|tell|me|us|do|does|did|"
    r"can|could|would|should|i|we|you|it|this|that|these|those)\b",
    re.IGNORECASE,
)


def _normalizeMatchText(text: Any) -> str:
    """匹配归一：小写后只留字母/数字/汉字（含 CJK），去空白与标点。"""
    return re.sub(r"[^\w]+", "", str(text or "").lower(), flags=re.UNICODE).replace("_", "")


def _stripQueryNoise(text: Any) -> str:
    raw = str(text or "").lower()
    raw = _EN_MATCH_STOP.sub(" ", raw)
    for phrase in _MATCH_QUERY_NOISE:
        raw = raw.replace(phrase, " ")
    return raw


def _bigramSet(text: str) -> set:
    if len(text) < 2:
        return set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _standingMatchScore(query: str, storedQuestion: str) -> float:
    """自然问句 ↔ 常驻答案主题短语的确定性匹配分（0..1）。"""
    q = _normalizeMatchText(query)
    s = _normalizeMatchText(storedQuestion)
    if not q or not s:
        return 0.0
    if q == s or s in q or q in s:
        return 1.0
    stripped = _normalizeMatchText(_stripQueryNoise(query))
    if stripped and (stripped == s or stripped in s or s in stripped):
        return 1.0
    qb = _bigramSet(stripped or q)
    sb = _bigramSet(s)
    if not qb or not sb:
        return 0.0
    return len(qb & sb) / len(qb)


def standingBlockId(question: str) -> str:
    """稳定块 id：同一问题签名永远映射到同一 blockId（跨刷新不变）。"""
    return f"block:{questionSignature(question)[:12]}:main"


def _structuredBodyFromParts(
    question: str, answer: str, basedOn: List[str], updatedAt: Any,
) -> Dict[str, Any]:
    return {
        "version": 1,
        "sections": [
            {
                "id": "main",
                "blocks": [
                    {
                        "blockId": standingBlockId(question),
                        "text": str(answer or ""),
                        "sourceIds": [str(item) for item in (basedOn or [])],
                        "updatedAt": str(updatedAt or ""),
                        "retracted": False,
                        "retractedReason": "",
                    }
                ],
            }
        ],
    }


def _parseStructuredBody(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, dict):
        return raw if isinstance(raw.get("sections"), list) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if isinstance(parsed, dict) and isinstance(parsed.get("sections"), list):
        return parsed
    return None


def _structuredText(body: Dict[str, Any]) -> str:
    parts: List[str] = []
    for section in (body or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        for block in section.get("blocks") or []:
            if isinstance(block, dict):
                text = str(block.get("text") or "").strip()
                if text:
                    parts.append(text)
    return "\n".join(parts)


def _mergeStructuredBody(
    question: str,
    answer: str,
    basedOn: List[str],
    updatedAt: Any,
    previous: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """沿用既有块 id 更新 main 块（块 id 稳定），并保留其它块与历史字段。"""
    if previous and isinstance(previous.get("sections"), list):
        body = json.loads(json.dumps(previous))
        sections = body.get("sections") or []
        for section in sections:
            if not isinstance(section, dict):
                continue
            for block in section.get("blocks") or []:
                if isinstance(block, dict) and block.get("blockId") == standingBlockId(question):
                    block["text"] = str(answer or "")
                    block["sourceIds"] = [str(item) for item in (basedOn or [])]
                    block["updatedAt"] = str(updatedAt or "")
                    return body
        mainBlock = {
            "blockId": standingBlockId(question),
            "text": str(answer or ""),
            "sourceIds": [str(item) for item in (basedOn or [])],
            "updatedAt": str(updatedAt or ""),
            "retracted": False,
            "retractedReason": "",
        }
        if sections and isinstance(sections[0], dict):
            sections[0].setdefault("blocks", []).append(mainBlock)
        else:
            sections.append({"id": "main", "blocks": [mainBlock]})
        return body
    return _structuredBodyFromParts(question, answer, basedOn, updatedAt)


def _applyRetractionToBody(body: Dict[str, Any], retracted: List[Dict[str, str]]) -> bool:
    """把失效引用写进对应块 text（显式段落+保留原答案）并标 retracted；有变化返回 True。"""
    if not retracted:
        return False
    retractedReasons = {
        str(item.get("id") or ""): str(item.get("reason") or "") for item in retracted
    }
    changed = False
    for section in (body or {}).get("sections") or []:
        if not isinstance(section, dict):
            continue
        for block in section.get("blocks") or []:
            if not isinstance(block, dict):
                continue
            sourceIds = [str(s) for s in (block.get("sourceIds") or [])]
            hits = [sid for sid in sourceIds if sid in retractedReasons]
            if not hits:
                continue
            markerParts = "；".join(f"{sid}（{retractedReasons[sid]}）" for sid in hits)
            marker = "\n[引用已失效：该块部分依据记忆已被取代或遗忘——" + markerParts + "]"
            text = str(block.get("text") or "")
            if marker not in text:
                block["text"] = (text + marker).strip()
                changed = True
            if not block.get("retracted"):
                block["retracted"] = True
                changed = True
            if block.get("retractedReason") != markerParts:
                block["retractedReason"] = markerParts
                changed = True
    return changed


def _standingRowToAnswer(row: Any) -> Dict[str, Any]:
    """SQLite 行/dict → 读面返回形状（唯一组装点）。"""
    def _get(key: str, index: int, default=None):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            try:
                return row[index]
            except (KeyError, IndexError, TypeError):
                return default

    question = _get("question", 0)
    answer = _get("answer", 1)
    basedOn = json.loads(_get("based_on", 2) or "[]")
    refreshedAt = _get("refreshed_at", 3)
    rawBody = _get("structured_body", 4, "")
    body = _parseStructuredBody(rawBody) or _structuredBodyFromParts(
        str(question or ""), str(answer or ""), basedOn, refreshedAt or "",
    )
    try:
        version = int(_get("answer_version", 5, 1) or 1)
    except (TypeError, ValueError):
        version = 1
    result = {
        "question": question,
        "answer": answer,
        "based_on": basedOn,
        "refreshed_at": refreshedAt,
        "structured_body": body,
        "answer_version": version,
    }
    # HS-07：无 stale/invalid 标记时键集与旧读面逐位一致；有标记则显式带出。
    info = _bodyFreshness(body)
    if info:
        result["stale"] = info["stale"]
        result["invalid"] = info["invalid"]
        result["freshnessHint"] = info["hint"]
        for key in ("staleSince", "staleReason", "invalidSince", "invalidReason"):
            if info.get(key):
                result[key] = info[key]
    return result


def _bodyFreshness(body: Any) -> Optional[Dict[str, Any]]:
    """HS-07：常驻答案正文新鲜度读面（门控关闭时一律不提示）。"""
    if not isinstance(body, dict):
        return None
    try:
        from neurova.cognitive_layers.memory_layer.freshness import (
            freshnessInfo,
            memoryFreshnessEnabled,
        )

        if not memoryFreshnessEnabled():
            return None
        return freshnessInfo(body)
    except Exception:  # noqa: BLE001 - 新鲜度读面失败不阻断答案读取
        return None


def _persist_conn(manager: Any) -> Optional[sqlite3.Connection]:
    return getattr(manager, "_persist_conn", None)


def _scope(manager: Any, chat_scope: str) -> Optional[Tuple[str, str, str, str]]:
    """当前四元作用域；任一为空或 chat_scope 非法即 None（fail-closed）。"""
    from neurova.collaboration.memory_scope import isExplicitScope

    agent_id = str(getattr(manager, "_agent_id", "") or "")
    neuser_id = str(getattr(manager, "_eff_neuser_id", lambda: "")() or "")
    user_id = str(getattr(manager, "_eff_user_id", lambda: "")() or "")
    chat_scope = str(chat_scope or "")
    if not agent_id or not neuser_id or not user_id or not isExplicitScope(chat_scope):
        return None
    return (agent_id, neuser_id, user_id, chat_scope)


def _memoriesInScope(manager: Any, scope: Tuple[str, str, str, str]) -> Dict[str, Any]:
    from neurova.collaboration.memory_scope import scope_from_metadata

    scoped = {}
    for mem in (getattr(manager, "_memories", {}) or {}).values():
        memScope = (
            str(getattr(mem, "agent_id", "") or ""),
            str(getattr(mem, "neuser_id", "") or ""),
            str(getattr(mem, "user_id", "") or ""),
            scope_from_metadata(getattr(mem, "metadata", {}) or {}),
        )
        if memScope == scope:
            scoped[str(getattr(mem, "id", ""))] = mem
    return scoped


def upsertStandingAnswer(
    manager: Any,
    question: str,
    answer: str,
    based_on: Optional[List[str]] = None,
    now: Optional[datetime] = None,
    *,
    chat_scope: str = "direct",
    structured_body: Optional[Dict[str, Any]] = None,
    delta_ops: Optional[List[Dict[str, Any]]] = None,
) -> bool:
    """写入/覆盖一条常驻答案（同签名不新增行；结构化正文+版本历史，HS-06）。

    作用域三元组不全时不落行（fail-closed，返回 False）。写入原子：主表 + 历史
    快照同事务，任一失败回滚（不留半写状态）；块 id 沿用既有 main 块（稳定）。
    """
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None or not (question or "").strip():
        return False
    scopedMemories = _memoriesInScope(manager, scope)
    for memoryId in based_on or []:
        if str(memoryId) not in scopedMemories:
            return False
    now = now or datetime.now(timezone.utc)
    iso = now.isoformat(timespec="seconds")
    basedOn = [str(item) for item in (based_on or [])]
    sig = questionSignature(question)
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        existing = None
        try:
            existingRow = conn.execute(
                "SELECT question, answer, based_on, refreshed_at, structured_body,"
                " answer_version FROM standing_answers WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? AND question_signature=?",
                (*scope, sig),
            ).fetchone()
            if existingRow is not None:
                existing = _standingRowToAnswer(existingRow)
        except sqlite3.Error:
            existing = None
        if structured_body is not None:
            body = json.loads(json.dumps(structured_body))
        else:
            body = _mergeStructuredBody(
                question, answer, basedOn, iso,
                existing.get("structured_body") if existing else None,
            )
        if delta_ops is not None:
            body["lastDelta"] = delta_ops
        # HS-07：重算/覆写产生新答案 → 上次的新鲜度标记失效，随新版本清除。
        try:
            from neurova.cognitive_layers.memory_layer.freshness import clearFreshnessFields

            clearFreshnessFields(body)
        except Exception:  # noqa: BLE001 - 字段清理失败不影响写入
            pass
        version = int(existing.get("answer_version") or 0) + 1 if existing else 1
        bodyJson = json.dumps(body, ensure_ascii=False)
        basedOnJson = json.dumps(basedOn, ensure_ascii=False)
        try:
            conn.execute(
                """INSERT INTO standing_answers
                   (agent_id, neuser_id, user_id, chat_scope, question_signature, question,
                    answer, based_on, refreshed_at, created_at, updated_at,
                    structured_body, answer_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(agent_id, neuser_id, user_id, chat_scope, question_signature) DO UPDATE SET
                     question=excluded.question, answer=excluded.answer,
                     based_on=excluded.based_on, refreshed_at=excluded.refreshed_at,
                     updated_at=excluded.updated_at,
                     structured_body=excluded.structured_body,
                     answer_version=excluded.answer_version""",
                (
                    scope[0], scope[1], scope[2], scope[3], sig,
                    question, answer, basedOnJson, iso, iso, iso,
                    bodyJson, version,
                ),
            )
            conn.execute(
                """INSERT OR REPLACE INTO standing_answer_versions
                   (agent_id, neuser_id, user_id, chat_scope, question_signature, version,
                    question, answer, structured_body, based_on, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*scope, sig, version, question, answer, bodyJson, basedOnJson, iso),
            )
            conn.execute(
                "DELETE FROM standing_answer_versions WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? AND question_signature=? AND version <= ?",
                (*scope, sig, version - STANDING_HISTORY_LIMIT),
            )
            conn.commit()
        except Exception as e:  # noqa: BLE001 - 写失败回滚（主表/历史零变更）
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            logger.warning("常驻答案写入失败（已回滚）: %s", e)
            return False
    return True


def lookupStandingAnswer(
    manager: Any, question: str, *, chat_scope: str = "direct",
) -> Optional[Dict[str, Any]]:
    """按当前作用域读常驻答案（纯 DB read；门 off 直通 None）。

    先走精确签名快路径；未命中时在同一作用域内按确定性主题匹配找唯一最佳
    （refresh 写入的是主题短语，自然问句需经 `_standingMatchScore` 归一）。
    覆盖不足或出现同分（歧义）一律返回 None——不猜一个答案注入。
    """
    if not standingGateEnabled():
        return None
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if (
        scope is None
        or not isinstance(conn, sqlite3.Connection)
        or not (question or "").strip()
    ):
        return None
    selectSql = (
        "SELECT question, answer, based_on, refreshed_at, structured_body, answer_version"
        " FROM standing_answers"
        " WHERE agent_id = ? AND neuser_id = ? AND user_id = ? AND chat_scope = ?"
    )
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        row = conn.execute(
            selectSql + " AND question_signature = ?",
            (scope[0], scope[1], scope[2], scope[3], questionSignature(question)),
        ).fetchone()
        if row is not None:
            return _standingRowToAnswer(row)
        candidates = conn.execute(
            selectSql + " ORDER BY updated_at DESC LIMIT ?",
            (scope[0], scope[1], scope[2], scope[3], STANDING_MATCH_MAX_ROWS),
        ).fetchall()
    if not candidates:
        return None
    scored = []
    for candidate in candidates:
        storedQuestion = str(
            candidate[0] if not isinstance(candidate, dict) else candidate.get("question", "")
        )
        score = _standingMatchScore(question, storedQuestion)
        if score > 0.0:
            scored.append((score, candidate))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    bestScore, bestRow = scored[0]
    if bestScore < STANDING_MATCH_COVERAGE:
        return None
    if len(scored) > 1 and abs(scored[1][0] - bestScore) < 1e-9:
        return None  # 同分主题（如泛问「我的偏好」命中多条）→ fail-safe 不猜
    return _standingRowToAnswer(bestRow)


def _retractionStateForBasedOn(
    scoped_memories: Dict[str, Any], basedOn: List[str],
) -> Dict[str, Any]:
    """按作用域快照校验 basedOn 健康状态（valid/retracted；lookup 与刷新共用）。"""
    from neurova.cognitive_layers.memory_layer.freshness import retractionStatusOf

    scoped_ids = set(scoped_memories)
    valid: List[str] = []
    retracted: List[Dict[str, str]] = []
    for bid in basedOn or []:
        if bid not in scoped_ids:
            retracted.append({"id": bid, "reason": "source row no longer in scope"})
            continue
        status = retractionStatusOf(scoped_memories[bid])
        if status["retracted"]:
            reason = "superseded" if status["reason"] == "superseded" else "forgotten"
            retracted.append({"id": bid, "reason": reason})
            continue
        valid.append(bid)
    return {"valid": valid, "retracted": retracted}


def _standingHealthForHit(
    manager: Any, hit: Dict[str, Any], chat_scope: str,
) -> Optional[Dict[str, Any]]:
    """C4：按已命中的读面行校验 basedOn 健康状态（lookup 一次、健康校验复用）。"""
    target_scope = _scope(manager, chat_scope)
    if target_scope is None:
        return None
    state = _retractionStateForBasedOn(
        _memoriesInScope(manager, target_scope), hit["based_on"],
    )
    return {"question": hit["question"], **state}


def standingAnswerHealth(
    manager: Any, question: str, *, chat_scope: str = "direct",
) -> Optional[Dict[str, Any]]:
    """C4：常驻答案 basedOn 引用的健康校验（反撤回诚实形态）。

    逐引用行查现状态：行不在本作用域快照（被物理清理）或 lifecycle=
    forgotten（软删/世代失效）→ retracted（带原因）；其余 → valid。判定
    只查当前作用域快照（scopedMemoryObjects 同款仲裁面），不新增跨作用域
    读取。门 off 时返回 None（与 lookup 同门）。
    """
    if not standingGateEnabled():
        return None
    hit = lookupStandingAnswer(manager, question, chat_scope=chat_scope)
    if hit is None:
        return None
    return _standingHealthForHit(manager, hit, chat_scope)


def standingAnswerMemories(
    manager: Any, query: str, *, chat_scope: str = "direct",
) -> Optional[List[Dict[str, Any]]]:
    """C3/C4 唯一消费入口：命中返回可直接注入的列表；未命中/门 off 返回 None。

    `UnifiedContextInjector` 与主聊天检索链（`ChatRetrievalMixin`）共用本函数，
    不再各写一份 lookup + 反撤回拼接（单一事实源）。
    """
    hit = lookupStandingAnswer(manager, query, chat_scope=chat_scope)
    if hit is None:
        return None
    body = json.loads(json.dumps(
        hit.get("structured_body")
        or _structuredBodyFromParts(
            str(hit.get("question") or ""), str(hit.get("answer") or ""),
            hit.get("based_on") or [], hit.get("refreshed_at") or "",
        )
    ))
    content = _structuredText(body) or str(hit.get("answer") or "")
    health = _standingHealthForHit(manager, hit, chat_scope)
    if health and health.get("retracted"):
        if _applyRetractionToBody(body, health["retracted"]):
            # HS-06：反撤回改写块并写回（原答案保留 + 显式失效说明），失败不阻断注入
            _persistStructuredRewrite(manager, hit, body, chat_scope)
        content = _structuredText(body) or content
    # HS-07：stale/invalid 标记在注入内容与 metadata 上显式带出，不静默忽略。
    freshness = _bodyFreshness(body)
    freshnessHint = freshness["hint"] if freshness else ""
    if freshnessHint and freshnessHint not in content:
        content = (content + "\n" + freshnessHint).strip()
    metadata = {
        "standing_answer": True,
        "based_on": hit["based_on"],
        "refreshed_at": hit["refreshed_at"],
        "question": hit["question"],
        "answer_version": hit.get("answer_version"),
    }
    if freshness:
        metadata["stale"] = freshness["stale"]
        metadata["invalid"] = freshness["invalid"]
        metadata["freshness_hint"] = freshnessHint
        if freshness.get("staleReason"):
            metadata["stale_reason"] = freshness["staleReason"]
    return [
        {
            "id": f"standing:{questionSignature(hit['question'])}",
            "content": content,
            "score": 1.0,
            "memory_type": "standing_answer",
            "metadata": metadata,
            "temperature": 100.0,
        }
    ]


def _retractionSuffix(retracted: List[Dict[str, str]]) -> str:
    """C4：失效引用的显式标记后缀（注入文本拼接用）。"""
    if not retracted:
        return ""
    parts = "；".join(
        f"{item['id']}（{item['reason']}）" for item in retracted
    )
    return (
        "\n[引用已失效：该答案的部分依据记忆已被取代或遗忘——" + parts + "]"
    )


def _getStandingRow(
    conn: sqlite3.Connection, scope: Tuple[str, str, str, str], question: str,
) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT question, answer, based_on, refreshed_at, structured_body, answer_version"
        " FROM standing_answers WHERE agent_id=? AND neuser_id=? AND user_id=?"
        " AND chat_scope=? AND question_signature=?",
        (*scope, questionSignature(question)),
    ).fetchone()
    if row is None:
        return None
    return _standingRowToAnswer(row)


def _persistStructuredRewrite(
    manager: Any, hit: Dict[str, Any], body: Dict[str, Any], chat_scope: str,
) -> bool:
    """HS-06：反撤回改写后的结构化正文写回主表并追加历史版本（原子，失败告警）。"""
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None:
        return False
    question = str(hit.get("question") or "")
    if not question:
        return False
    text = _structuredText(body)
    version = int(hit.get("answer_version") or 1) + 1
    nowIso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    sig = questionSignature(question)
    basedOn = [str(item) for item in (hit.get("based_on") or [])]
    bodyJson = json.dumps(body, ensure_ascii=False)
    basedOnJson = json.dumps(basedOn, ensure_ascii=False)
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        try:
            conn.execute(
                "UPDATE standing_answers SET answer=?, structured_body=?, answer_version=?,"
                " updated_at=? WHERE agent_id=? AND neuser_id=? AND user_id=?"
                " AND chat_scope=? AND question_signature=?",
                (text, bodyJson, version, nowIso, *scope, sig),
            )
            conn.execute(
                """INSERT OR REPLACE INTO standing_answer_versions
                   (agent_id, neuser_id, user_id, chat_scope, question_signature, version,
                    question, answer, structured_body, based_on, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (*scope, sig, version, question, text, bodyJson, basedOnJson, nowIso),
            )
            conn.execute(
                "DELETE FROM standing_answer_versions WHERE agent_id=? AND neuser_id=?"
                " AND user_id=? AND chat_scope=? AND question_signature=? AND version <= ?",
                (*scope, sig, version - STANDING_HISTORY_LIMIT),
            )
            conn.commit()
        except Exception as e:  # noqa: BLE001 - 改写落库失败不阻断注入（留告警）
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            logger.warning("常驻答案反撤回改写落库失败（不阻断注入）: %s", e)
            return False
    hit["answer"] = text
    hit["structured_body"] = body
    hit["answer_version"] = version
    return True


def getStandingAnswerHistory(
    manager: Any, question: str, *, chat_scope: str = "direct",
    limit: int = STANDING_HISTORY_LIMIT,
) -> List[Dict[str, Any]]:
    """HS-06：按作用域读常驻答案版本历史（最新在前；上限 STANDING_HISTORY_LIMIT）。"""
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None or not (question or "").strip():
        return []
    sig = questionSignature(question)
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        rows = conn.execute(
            "SELECT version, question, answer, structured_body, based_on, created_at"
            " FROM standing_answer_versions WHERE agent_id=? AND neuser_id=? AND user_id=?"
            " AND chat_scope=? AND question_signature=? ORDER BY version DESC LIMIT ?",
            (*scope, sig, max(1, min(int(limit or STANDING_HISTORY_LIMIT), STANDING_HISTORY_LIMIT))),
        ).fetchall()

    def _v(row: Any, key: str, index: int):
        try:
            return row[key]
        except (KeyError, IndexError, TypeError):
            try:
                return row[index]
            except (KeyError, IndexError, TypeError):
                return None

    out: List[Dict[str, Any]] = []
    for row in rows:
        try:
            basedOn = json.loads(_v(row, "based_on", 4) or "[]")
        except (ValueError, TypeError):
            basedOn = []
        out.append({
            "version": int(_v(row, "version", 0) or 0),
            "question": _v(row, "question", 1),
            "answer": _v(row, "answer", 2),
            "structured_body": _parseStructuredBody(_v(row, "structured_body", 3)),
            "based_on": basedOn,
            "created_at": _v(row, "created_at", 5),
        })
    return out


def _parseSynthesisJson(text: str) -> Optional[Dict[str, Any]]:
    """从 LLM 输出解析首个 JSON 对象（剥代码围栏）；畸形返回 None。"""
    cleaned = re.sub(r"```(?:json)?|```", "", text or "")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
    except Exception as exc:  # noqa: BLE001 - LLM 输出不可信，但畸形原文要留痕
        logger.warning("常驻答案合成 JSON 解析失败: %s: %s", type(exc).__name__, exc)
        return None
    return value if isinstance(value, dict) else None


def _hasDeictic(text: str) -> bool:
    """答案里出现指代/指示词即判不自包含。"""
    return any(term in (text or "") for term in _DEICTIC_TERMS)


def synthesizeStandingAnswer(
    topic: str,
    evidence: List[Any],
    llmFn: Callable[[str], str],
    *,
    scope: Any = None,
) -> Optional[Tuple[str, List[str]]]:
    """用同作用域证据合成一条常驻答案；失败返回 None（调用方保留基线）。

    证据约束：answer 只允许来自 evidence；used_ids 必须是 evidence id 的
    子集；答案不得含指代词、长度有界。任何一条不满足都拒绝。
    """
    import time as _time

    from neurova.cognitive_layers.memory_layer.llm_request_ledger import (
        PURPOSE_STANDING_SYNTHESIS,
        STATUS_FAILED,
        STATUS_OK,
        classifyLlmError,
        recordLlmRequest,
    )

    evidenceIds = [
        str(getattr(mem, "id", "") or "")
        for mem in evidence
        if str(getattr(mem, "id", "") or "")
    ]
    if len(evidenceIds) < SYNTH_MIN_EVIDENCE:
        return None
    lines = "\n".join(
        f"- [{str(getattr(mem, 'id', '') or '')}] "
        f"{(getattr(mem, 'content', '') or '').strip()}"
        for mem in evidence[:8]
    )
    prompt = (
        "你是记忆编译器。只使用下面的证据行合成一条常驻答案，不得新增证据外信息。\n"
        "要求：答案自包含、不得使用代词/指示词（他/她/它/这个/那个/该/其等）；"
        f"长度 {SYNTH_MIN_ANSWER_CHARS}–{SYNTH_MAX_ANSWER_CHARS} 字。\n"
        '只输出 JSON：{"answer": "……", "used_ids": ["证据 id", "……"]}。\n'
        f"主题：{topic}\n证据：\n{lines}"
    )
    t0 = _time.monotonic()
    try:
        raw = llmFn(prompt)
    except Exception as exc:  # noqa: BLE001 - 合成失败不阻断睡眠
        recordLlmRequest(
            purpose=PURPOSE_STANDING_SYNTHESIS, model="llm_fn",
            latency_ms=(_time.monotonic() - t0) * 1000.0,
            status=STATUS_FAILED, error_kind=classifyLlmError(exc),
            prompt=prompt, scope=scope,
        )
        _SYNTH_COUNTERS["failed"] += 1
        logger.warning("常驻答案合成失败（保留基线）: %s", exc)
        return None
    recordLlmRequest(
        purpose=PURPOSE_STANDING_SYNTHESIS, model="llm_fn",
        latency_ms=(_time.monotonic() - t0) * 1000.0,
        status=STATUS_OK, prompt=prompt, reply=raw, scope=scope,
    )
    parsed = _parseSynthesisJson(raw)
    if not parsed:
        _SYNTH_COUNTERS["rejected"] += 1
        return None
    answer = str(parsed.get("answer") or "").strip()
    usedRaw = parsed.get("used_ids") or []
    if not isinstance(usedRaw, list):
        _SYNTH_COUNTERS["rejected"] += 1
        return None
    usedIds = [str(item) for item in usedRaw if str(item)]
    if (
        not answer
        or len(answer) < SYNTH_MIN_ANSWER_CHARS
        or len(answer) > SYNTH_MAX_ANSWER_CHARS
        or _hasDeictic(answer)
        or not usedIds
        or any(item not in evidenceIds for item in usedIds)
    ):
        _SYNTH_COUNTERS["rejected"] += 1
        return None
    return answer, usedIds


def _groupRefreshTopics(memories: List[Any]) -> Dict[str, List[Any]]:
    """按确定性主题词把可进常驻答案的记忆归组（刷新与 dry-run 预览共用）。"""
    by_topic: Dict[str, List[Any]] = {}
    for mem in memories:
        metadata = getattr(mem, "metadata", {}) or {}
        if (metadata.get("_triage") or {}).get("kind") not in (None, "change_or_new"):
            continue  # chatter/restates 不进常驻答案（与归纳同一准入口径）
        content = (getattr(mem, "content", "") or "").strip()
        if len(content) < 6:
            continue
        topic = _topicOf(content)
        if topic:
            by_topic.setdefault(topic, []).append(mem)
    return by_topic


def refreshStandingAnswers(
    manager: Any,
    now: Optional[datetime] = None,
    *,
    chat_scope: str = "direct",
    llmFn: Optional[Callable[[str], str]] = None,
) -> int:
    """睡眠尾刷新：从本作用域 change_or_new 记忆固化常驻答案。

    首版形态：把候选行（triage=change_or_new 且有内容）按主题词归组，每组
    固化一条常驻答案（question=主题词签名、answer=证据行内容清单、basedOn
    =源行 id——**basedOn 必须指向本作用域真实源行**）。M3 起，若合成门控开
    且注入 llmFn，每组先尝试带证据约束的合成；合成失败/被拒保留确定性基线。
    返回写下的主题列表。
    """
    from neurova.cognitive_layers.memory_layer.memory_operation_log import (
        OPERATION_REFRESH,
        OUTCOME_OK,
        OUTCOME_SKIPPED,
        recordMemoryOperation,
    )
    import time as _time

    _opStart = _time.perf_counter()
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None:
        recordMemoryOperation(
            OPERATION_REFRESH, OUTCOME_SKIPPED, reason="invalid_scope",
            durationMs=(_time.perf_counter() - _opStart) * 1000.0, scope=scope,
        )
        return 0
    now = now or datetime.now(timezone.utc)
    memories = list(_memoriesInScope(manager, scope).values())
    by_topic = _groupRefreshTopics(memories)
    # HS-24：刷新 gate 走统一类型化微判决（默认 deterministic 与既有门控逐值一致）
    from neurova.cognitive_layers.memory_layer.decision_engine import askBool

    synthesisGate = standingSynthesisEnabled() and llmFn is not None
    gateDecision = askBool(
        "是否启用常驻答案 LLM 合成", scope=scope, default=synthesisGate,
        deterministic=lambda: synthesisGate, llmFn=llmFn, useCache=False,
    )
    synthesize = bool(gateDecision.get("value"))
    synthGroups = 0
    written: List[str] = []
    for topic, members in by_topic.items():
        evidence_ids = [str(getattr(m, "id", "") or "") for m in members[:8]]
        existing = None
        try:
            existing = _getStandingRow(conn, scope, topic)
        except sqlite3.Error:
            existing = None
        if existing is not None and existing.get("answer"):
            oldIds = [str(item) for item in (existing.get("based_on") or [])]
            if oldIds == evidence_ids:
                # HS-06：证据未变 → 零 LLM、零写入、整行逐字节不变；仅失效引用做改写
                health = _retractionStateForBasedOn(
                    _memoriesInScope(manager, scope), oldIds,
                )
                if health.get("retracted"):
                    body = json.loads(json.dumps(
                        existing.get("structured_body")
                        or _structuredBodyFromParts(
                            topic, str(existing.get("answer") or ""), oldIds,
                            existing.get("refreshed_at") or "",
                        )
                    ))
                    if _applyRetractionToBody(body, health["retracted"]):
                        body["lastDelta"] = [{
                            "op": "mark_retracted",
                            "blockId": standingBlockId(topic),
                            "sources": [item["id"] for item in health["retracted"]],
                        }]
                        if _persistStructuredRewrite(manager, existing, body, chat_scope):
                            written.append(topic)
                continue
        answer = "；".join(
            (getattr(m, "content", "") or "").strip() for m in members[:4]
        )
        if (
            synthesize
            and len(members) >= SYNTH_MIN_EVIDENCE
            and synthGroups < SYNTH_MAX_GROUPS_PER_CYCLE
        ):
            synthGroups += 1
            synthesized = synthesizeStandingAnswer(topic, members, llmFn, scope=scope)
            if synthesized is not None:
                answer, evidence_ids = synthesized
                _SYNTH_COUNTERS["written"] += 1
            else:
                _SYNTH_COUNTERS["fallback"] += 1
        changed = (
            existing is None
            or str(existing.get("answer") or "") != answer
            or [str(item) for item in (existing.get("based_on") or [])] != [
                str(x) for x in evidence_ids
            ]
        )
        delta_ops = [{
            "op": "upsert_block" if changed else "noop",
            "blockId": standingBlockId(topic),
        }]
        if upsertStandingAnswer(
            manager, topic, answer, evidence_ids, now=now, chat_scope=chat_scope,
            delta_ops=delta_ops,
        ):
            written.append(topic)
        if len(written) >= REFRESH_MAX_MEMORIES:
            break
    if written:
        logger.info("常驻答案刷新: scope=%s 写入 %d 条", scope, len(written))
    recordMemoryOperation(
        OPERATION_REFRESH, OUTCOME_OK if written else OUTCOME_SKIPPED,
        reason="refreshed" if written else "no_changes",
        durationMs=(_time.perf_counter() - _opStart) * 1000.0, scope=scope,
    )
    return written


def _topicOf(content: str) -> Optional[str]:
    """确定性主题词提取：命中偏好/流程/约定类前缀的首个短语（零模型）。"""
    for marker in ("偏好", "流程", "约定", "口径", "规则"):
        idx = content.find(marker)
        if idx >= 0:
            head = content[max(0, idx - 6):idx + 10].strip()
            return head or None
    return None


class _NullLock:
    """无锁上下文兜底（manager._persist_db_lock 缺席时的占位）。"""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False
