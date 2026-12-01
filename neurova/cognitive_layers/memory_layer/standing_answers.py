# -*- coding: utf-8 -*-
"""C3：常驻答案读面（standing answer，超越计划批次三）。

经济学（对照批 mental model 形态）：对稳定问题一次合成、之后读库——
读取路径是**纯 DB read**（零检索、零 LLM），injector 命中时短路实时检索。
首版答案正文来自确定性固化（refresh 从 change_or_new 记忆固化证据清单
形态），LLM 合成留给 W1 抽取档/后续卡——本模块不引入任何模型调用。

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
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 门控环境变量（默认 on；显式 off 关闭）
STANDING_GATE_ENV = "NEUROVA_STANDING_ANSWERS"

#: 刷新的候选行数上限（有界）
REFRESH_MAX_MEMORIES = 200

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


def questionSignature(question: str) -> str:
    """问题签名（单点）：归一化空白+小写后 sha256 前 16 位。"""
    normalized = "".join((question or "").split()).lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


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
) -> bool:
    """写入/覆盖一条常驻答案（同签名不新增行）。

    作用域三元组不全时不落行（fail-closed，返回 False）——不存在「缺作用
    域的常驻答案」这种形态。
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
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        conn.execute(
            """INSERT INTO standing_answers
               (agent_id, neuser_id, user_id, chat_scope, question_signature, question,
                answer, based_on, refreshed_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(agent_id, neuser_id, user_id, chat_scope, question_signature) DO UPDATE SET
                 question=excluded.question, answer=excluded.answer,
                 based_on=excluded.based_on, refreshed_at=excluded.refreshed_at,
                 updated_at=excluded.updated_at""",
            (
                scope[0], scope[1], scope[2], scope[3], questionSignature(question),
                question, answer,
                json.dumps(list(based_on or []), ensure_ascii=False),
                iso, iso, iso,
            ),
        )
        conn.commit()
    return True


def lookupStandingAnswer(
    manager: Any, question: str, *, chat_scope: str = "direct",
) -> Optional[Dict[str, Any]]:
    """按当前作用域读常驻答案（纯 DB read；门 off 直通 None）。"""
    if not standingGateEnabled():
        return None
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None or not (question or "").strip():
        return None
    with getattr(manager, "_persist_db_lock", None) or _NullLock():
        row = conn.execute(
            "SELECT question, answer, based_on, refreshed_at FROM standing_answers"
            " WHERE agent_id = ? AND neuser_id = ? AND user_id = ? AND chat_scope = ?"
            " AND question_signature = ?",
            (scope[0], scope[1], scope[2], scope[3], questionSignature(question)),
        ).fetchone()
    if row is None:
        return None
    return {
        "question": row["question"],
        "answer": row["answer"],
        "based_on": json.loads(row["based_on"] or "[]"),
        "refreshed_at": row["refreshed_at"],
    }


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
    target_scope = _scope(manager, chat_scope)
    if target_scope is None:
        return None
    scoped_memories = _memoriesInScope(manager, target_scope)
    scoped_ids = set(scoped_memories)
    lifecycle_of = {
        memory_id: str(getattr(mem, "lifecycle_stage", "")).lower()
        for memory_id, mem in scoped_memories.items()
    }
    valid: List[str] = []
    retracted: List[Dict[str, str]] = []
    for bid in hit["based_on"]:
        if bid not in scoped_ids:
            retracted.append({"id": bid, "reason": "source row no longer in scope"})
            continue
        lifecycle = lifecycle_of.get(bid, "")
        if "forgotten" in lifecycle:
            metadata = getattr(scoped_memories[bid], "metadata", {}) or {}
            discipline = metadata.get("memoryDiscipline")
            status = discipline.get("status") if isinstance(discipline, dict) else None
            reason = "superseded" if status == "superseded" else "forgotten"
            retracted.append({"id": bid, "reason": reason})
            continue
        valid.append(bid)
    return {"question": hit["question"], "valid": valid, "retracted": retracted}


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


def refreshStandingAnswers(
    manager: Any, now: Optional[datetime] = None, *, chat_scope: str = "direct",
) -> int:
    """睡眠尾刷新：从本作用域 change_or_new 记忆确定性固化常驻答案。

    首版形态：把候选行（triage=change_or_new 且有内容）按主题词归组，每组
    固化一条常驻答案（question=主题词签名、answer=证据行内容清单、basedOn
    =源行 id——**basedOn 必须指向本作用域真实源行**）。答案正文的 LLM 合成
    留给 W1 抽取档。返回写下的行数。
    """
    scope = _scope(manager, chat_scope)
    conn = _persist_conn(manager)
    if scope is None or conn is None:
        return 0
    now = now or datetime.now(timezone.utc)
    memories = list(_memoriesInScope(manager, scope).values())
    by_topic: Dict[str, List[Any]] = {}
    for mem in memories:
        metadata = getattr(mem, "metadata", {}) or {}
        if (metadata.get("_triage") or {}).get("kind") not in (None, "change_or_new"):
            continue  # chatter/restates 不进常驻答案（与归纳同一准入口径）
        content = (getattr(mem, "content", "") or "").strip()
        if len(content) < 6:
            continue
        # 主题词：偏好/流程/约定/口径 类内容的首个关键词（确定性提取）
        topic = _topicOf(content)
        if topic:
            by_topic.setdefault(topic, []).append(mem)
    written: List[str] = []
    for topic, members in by_topic.items():
        evidence_ids = [getattr(m, "id", "") for m in members[:8]]
        answer = "；".join(
            (getattr(m, "content", "") or "").strip() for m in members[:4]
        )
        if upsertStandingAnswer(
            manager, topic, answer, evidence_ids, now=now, chat_scope=chat_scope,
        ):
            written.append(topic)
        if len(written) >= REFRESH_MAX_MEMORIES:
            break
    if written:
        logger.info("常驻答案刷新: scope=%s 写入 %d 条", scope, len(written))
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
