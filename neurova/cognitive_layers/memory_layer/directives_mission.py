# -*- coding: utf-8 -*-
"""HS-15 指令/使命硬规则（directives & mission）单源模块。

职责：
- SQLite 表 agent_directives（memory 域 v17 additive 迁移 + 四元作用域列）；
- 作用域与 tag 匹配解析 resolveDirectivesForTurn：只读当前作用域 enabled 条目，
  无 tags 条目始终生效，带 tags 条目与请求 tags 有交集才生效；
- 硬规则优先于软性格（渲染段标题显式声明并在 system prompt 中位于性格段之前）；
- 冲突显式报告 detectDirectiveConflicts（硬规则互斥 + 硬规则与 soft personality/soul
  冲突），绝不静默覆盖；
- 审计脱敏：配置写入/清空记 security.audit_logger（复用 sensitive_info.sanitizeSensitive
  脱敏摘要，不落敏感原文）。
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

KIND_DIRECTIVE = "directive"
KIND_MISSION = "mission"

_TABLE_SQL = """CREATE TABLE IF NOT EXISTS agent_directives (
    directive_id TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT 'default',
    neuser_id TEXT NOT NULL DEFAULT 'default',
    user_id TEXT NOT NULL DEFAULT 'default',
    chat_scope TEXT NOT NULL DEFAULT 'direct',
    kind TEXT NOT NULL DEFAULT 'directive',
    text TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    priority INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (agent_id, neuser_id, user_id, chat_scope, directive_id)
)"""
_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_agent_directives_scope_kind"
    " ON agent_directives(agent_id, neuser_id, user_id, chat_scope, kind, enabled)"
)


def ensureAgentDirectivesSchema(conn: sqlite3.Connection) -> None:
    """幂等建表（逐条 execute，严禁 executescript 隐式 COMMIT 破坏迁移事务）。"""
    conn.execute(_TABLE_SQL)
    conn.execute(_INDEX_SQL)


def _normalizeScope(scope: Any) -> Tuple[str, str, str, str]:
    from neurova.cognitive_layers.memory_layer.entity_normalization import normalizeScope

    return normalizeScope(scope)


def _persistConn(manager: Any) -> Optional[sqlite3.Connection]:
    conn = getattr(manager, "_persist_conn", None)
    if isinstance(conn, sqlite3.Connection):
        return conn
    return None


def _sanitizeText(text: Any) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    try:
        from neurova.security.sensitive_info import sanitizeSensitive

        return sanitizeSensitive(raw)
    except Exception as e:  # noqa: BLE001 - 脱敏失败不落原文
        logger.warning("指令脱敏失败（不落原文）: %s", e)
        return "[REDACTED]"


def _auditDirectivesChange(
    operator: str, scope: Tuple[str, str, str, str], oldSummary: str, newSummary: str,
) -> None:
    try:
        from neurova.security.audit_logger import get_audit_logger

        get_audit_logger().log_config_change(
            user_id=str(operator or "system"),
            config_key="agent_directives",
            old_value=_sanitizeText(oldSummary),
            new_value=_sanitizeText(newSummary),
        )
    except Exception as e:  # noqa: BLE001 - 审计失败不阻断配置主链路
        logger.warning("指令配置审计记录失败（不阻断）: %s", e)


def _normalizeDirectiveEntry(raw: Any, index: int) -> Optional[Dict[str, Any]]:
    now = time.time()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        return {
            "directive_id": f"dir_{uuid.uuid4().hex[:12]}",
            "kind": KIND_DIRECTIVE,
            "text": text,
            "tags": [],
            "priority": 0,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }
    if isinstance(raw, dict):
        text = str(raw.get("text") or "").strip()
        if not text:
            return None
        rawTags = raw.get("tags") or []
        if isinstance(rawTags, str):
            rawTags = [t.strip() for t in rawTags.split(",") if t.strip()]
        tags = [str(t).strip() for t in rawTags if str(t).strip()]
        try:
            priority = int(raw.get("priority", 0) or 0)
        except (TypeError, ValueError):
            priority = 0
        return {
            "directive_id": str(raw.get("directive_id") or f"dir_{uuid.uuid4().hex[:12]}"),
            "kind": KIND_DIRECTIVE,
            "text": text,
            "tags": tags,
            "priority": priority,
            "enabled": bool(raw.get("enabled", True)),
            "created_at": now,
            "updated_at": now,
        }
    return None


def _rowToEntry(row: sqlite3.Row) -> Dict[str, Any]:
    try:
        tags = json.loads(row["tags_json"] or "[]")
    except (TypeError, ValueError):
        tags = []
    if not isinstance(tags, list):
        tags = []
    return {
        "directive_id": str(row["directive_id"]),
        "kind": str(row["kind"]),
        "text": str(row["text"]),
        "tags": [str(t) for t in tags],
        "priority": int(row["priority"] or 0),
        "enabled": bool(row["enabled"]),
        "created_at": float(row["created_at"] or 0.0),
        "updated_at": float(row["updated_at"] or 0.0),
    }


def setDirectivesForScope(
    manager: Any,
    *,
    scope: Any,
    directives: List[Any],
    mission: Optional[str] = None,
    operator: str = "system",
) -> Dict[str, Any]:
    """全量写入/覆盖当前四元作用域的 directives 与 mission（清空即回退旧行为）。"""
    conn = _persistConn(manager)
    if conn is None:
        return {"directives": [], "mission": "", "conflicts": [], "written": 0}
    agentId, neuserId, userId, chatScope = _normalizeScope(scope)
    oldView = listDirectivesForScope(manager, scope=scope)
    oldSummary = json.dumps(
        {"directives": [d["text"] for d in oldView["directives"]], "mission": oldView["mission"]},
        ensure_ascii=False,
    )
    now = time.time()
    entries: List[Dict[str, Any]] = []
    for idx, raw in enumerate(directives or []):
        entry = _normalizeDirectiveEntry(raw, idx)
        if entry is not None:
            # 落库前统一脱敏：密钥/手机号等敏感原文不得进入持久层（与审计同一引擎）
            entry["text"] = _sanitizeText(entry["text"])
            entries.append(entry)
    missionText = _sanitizeText(str(mission or "").strip())
    with conn:
        conn.execute(
            "DELETE FROM agent_directives WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?",
            (agentId, neuserId, userId, chatScope),
        )
        for entry in entries:
            conn.execute(
                "INSERT INTO agent_directives"
                " (directive_id, agent_id, neuser_id, user_id, chat_scope, kind, text,"
                "  tags_json, priority, enabled, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    entry["directive_id"], agentId, neuserId, userId, chatScope,
                    entry["kind"], entry["text"], json.dumps(entry["tags"], ensure_ascii=False),
                    entry["priority"], 1 if entry["enabled"] else 0,
                    entry["created_at"], entry["updated_at"],
                ),
            )
        if missionText:
            missionId = "mission_main"
            conn.execute(
                "INSERT INTO agent_directives"
                " (directive_id, agent_id, neuser_id, user_id, chat_scope, kind, text,"
                "  tags_json, priority, enabled, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    missionId, agentId, neuserId, userId, chatScope,
                    KIND_MISSION, missionText, "[]", 0, 1, now, now,
                ),
            )
    newSummary = json.dumps(
        {"directives": [e["text"] for e in entries], "mission": missionText},
        ensure_ascii=False,
    )
    _auditDirectivesChange(operator, (agentId, neuserId, userId, chatScope), oldSummary, newSummary)
    result = listDirectivesForScope(manager, scope=scope)
    result["written"] = len(entries) + (1 if missionText else 0)
    return result


def clearDirectivesForScope(
    manager: Any, *, scope: Any, operator: str = "system",
) -> int:
    """清空当前作用域全部 directives/mission（清配置即回退）。"""
    conn = _persistConn(manager)
    if conn is None:
        return 0
    agentId, neuserId, userId, chatScope = _normalizeScope(scope)
    oldView = listDirectivesForScope(manager, scope=scope)
    oldSummary = json.dumps(
        {"directives": [d["text"] for d in oldView["directives"]], "mission": oldView["mission"]},
        ensure_ascii=False,
    )
    with conn:
        cur = conn.execute(
            "DELETE FROM agent_directives WHERE agent_id=? AND neuser_id=? AND user_id=? AND chat_scope=?",
            (agentId, neuserId, userId, chatScope),
        )
        removed = int(cur.rowcount or 0)
    _auditDirectivesChange(operator, (agentId, neuserId, userId, chatScope), oldSummary, "")
    return removed


def listDirectivesForScope(manager: Any, *, scope: Any) -> Dict[str, Any]:
    """读取当前作用域原始配置（不做 tag 过滤）。"""
    conn = _persistConn(manager)
    if conn is None:
        return {"directives": [], "mission": ""}
    try:
        agentId, neuserId, userId, chatScope = _normalizeScope(scope)
    except Exception:  # noqa: BLE001 - 非法作用域按空返回
        return {"directives": [], "mission": ""}
    rows = conn.execute(
        "SELECT * FROM agent_directives WHERE agent_id=? AND neuser_id=? AND user_id=?"
        " AND chat_scope=? ORDER BY priority DESC, created_at ASC, directive_id ASC",
        (agentId, neuserId, userId, chatScope),
    ).fetchall()
    directives: List[Dict[str, Any]] = []
    mission = ""
    for row in rows:
        entry = _rowToEntry(row)
        if entry["kind"] == KIND_MISSION:
            mission = entry["text"]
        else:
            directives.append(entry)
    return {"directives": directives, "mission": mission}


# ── 冲突检测（确定性、零模型调用） ──────────────────────────────────────────────

_NEGATIVE_MARKERS = ("禁止", "严禁", "不得", "不要", "不能", "绝不", "避免", "不可")
_POSITIVE_MARKERS = ("允许", "必须", "务必", "总是", "始终", "可以", "推荐", "鼓励")
_STRIP_POLARITY_TOKENS = (
    "禁止", "严禁", "不得", "不要", "不能", "绝不", "避免", "不可",
    "允许", "必须", "务必", "总是", "始终", "可以", "推荐", "鼓励",
    "使用", "采用", "进行", "务必", "一定",
)
_POLARITY_RE = re.compile("|".join(sorted(_NEGATIVE_MARKERS + _POSITIVE_MARKERS, key=len, reverse=True)))


def _polarityOf(text: str) -> str:
    """返回 'negative' | 'positive' | ''。"""
    for marker in _NEGATIVE_MARKERS:
        if marker in text:
            return "negative"
    for marker in _POSITIVE_MARKERS:
        if marker in text:
            return "positive"
    return ""


def _coreTopic(text: str) -> str:
    s = str(text or "")
    for tok in _STRIP_POLARITY_TOKENS:
        s = s.replace(tok, "")
    return re.sub(r"[\s,，。.;；:：!！?？、\"'“”‘’()（）\[\]【】]", "", s)


def _commonSubstring(a: str, b: str, minLen: int = 3) -> str:
    if not a or not b:
        return ""
    longest = ""
    n = len(a)
    for i in range(n):
        for j in range(i + minLen, n + 1):
            sub = a[i:j]
            if sub in b and len(sub) > len(longest):
                longest = sub
    return longest


def detectDirectiveConflicts(
    directives: List[Dict[str, Any]],
    *,
    personality: str = "",
    soul: str = "",
) -> List[Dict[str, Any]]:
    """确定性检测硬规则互斥与硬规则 vs 软性格冲突（显式报告，不静默覆盖）。"""
    conflicts: List[Dict[str, Any]] = []
    items = [d for d in (directives or []) if isinstance(d, dict) and str(d.get("text") or "").strip()]

    # 1. 硬规则 vs 硬规则：极性相反且核心主题重叠
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            a, b = items[i], items[j]
            pa, pb = _polarityOf(str(a["text"])), _polarityOf(str(b["text"]))
            if not pa or not pb or pa == pb:
                continue
            topicA, topicB = _coreTopic(str(a["text"])), _coreTopic(str(b["text"]))
            overlap = _commonSubstring(topicA, topicB, minLen=3)
            if overlap:
                conflicts.append({
                    "kind": "directive_conflict",
                    "directive_id": str(a.get("directive_id") or ""),
                    "with_id": str(b.get("directive_id") or ""),
                    "conflict_with": "directive",
                    "reason": f"两条硬规则极性相反且主题重叠（{overlap}），请显式裁决",
                })

    # 2. 硬规则 vs 软性格/底设：否定型硬规则命中软性格中的对应肯定表达
    softSources = (
        ("personality", str(personality or "")),
        ("soul", str(soul or "")),
    )
    for item in items:
        text = str(item["text"])
        if _polarityOf(text) != "negative":
            continue
        topic = _coreTopic(text)
        if len(topic) < 2:
            continue
        for sourceName, softText in softSources:
            if not softText.strip():
                continue
            softCompact = re.sub(r"[\s,，。.;；:：!！?？、\"'“”‘’()（）\[\]【】]", "", softText)
            overlap = _commonSubstring(topic, softCompact, minLen=3) or (
                topic if len(topic) >= 2 and topic in softCompact else ""
            )
            if overlap:
                conflicts.append({
                    "kind": "soft_conflict",
                    "directive_id": str(item.get("directive_id") or ""),
                    "conflict_with": sourceName,
                    "reason": f"硬规则与软{sourceName}冲突（{overlap}）；硬规则优先",
                })
    return conflicts


def renderDirectivesSection(resolved: Dict[str, Any]) -> str:
    """渲染硬规则与使命段（无配置返回空串，逐字节零注入）。"""
    directives = list(resolved.get("directives") or [])
    mission = str(resolved.get("mission") or "").strip()
    conflicts = list(resolved.get("conflicts") or [])
    if not directives and not mission:
        return ""
    lines: List[str] = []
    if directives:
        lines.append("## 硬性指令（优先于性格与软规则，必须遵守）")
        for d in directives:
            lines.append(f"- [硬规则] {d.get('text', '')}")
    if mission:
        if lines:
            lines.append("")
        lines.append("## 使命")
        lines.append(f"- [使命] {mission}")
    if conflicts:
        lines.append("")
        lines.append(
            "[硬规则冲突提示] " + "；".join(str(c.get("reason") or "") for c in conflicts)
        )
    return "\n".join(lines)


def resolveDirectivesForTurn(
    manager: Any,
    *,
    scope: Any,
    tags: Optional[List[str]] = None,
    personality: str = "",
    soul: str = "",
) -> Dict[str, Any]:
    """解析当前回合生效的硬规则与使命（作用域 + tag 匹配 + 冲突报告 + 渲染段）。"""
    empty: Dict[str, Any] = {"directives": [], "mission": "", "conflicts": [], "section": ""}
    if manager is None or scope is None:
        return empty
    raw = listDirectivesForScope(manager, scope=scope)
    wantTags = {str(t).strip() for t in (tags or []) if str(t).strip()}
    active: List[Dict[str, Any]] = []
    for d in raw["directives"]:
        if not d.get("enabled", True):
            continue
        entryTags = set(d.get("tags") or [])
        if entryTags and not (entryTags & wantTags):
            continue
        active.append(d)
    active.sort(key=lambda d: (-int(d.get("priority") or 0), float(d.get("created_at") or 0.0), str(d.get("directive_id") or "")))
    conflicts = detectDirectiveConflicts(active, personality=personality, soul=soul)
    resolved = {
        "directives": active,
        "mission": raw["mission"],
        "conflicts": conflicts,
        "section": "",
    }
    resolved["section"] = renderDirectivesSection(resolved)
    return resolved
