# -*- coding: utf-8 -*-
"""P0-3：L2 场景 / L3 画像轻量摘要合成（确定性、作用域隔离、可重复刷新）。

与 TencentDB 的 L2/L3 资产化思路对应但自研：
- L2 场景 = 同一作用域内按 category 聚合（≥2 条活跃非摘要记忆）的稳定摘要行；
- L3 画像 = user_preference 类记忆聚合的长期画像行；
- 摘要行写回 memories 表（memory_type=pattern/category=reflection），metadata 带
  `digest_layer` / `digest_key` / `digest_sources` / `digest_prompt_version`，
  同一 key 幂等更新不新增；不写文件旁路，不跨作用域读写；
- 设计为在睡眠/空闲窗口调用（idle_tracker/sleep 已有 standing_answers 刷新点同形），
  零 LLM、零额外依赖、内容有界；确定性规则即「可插拔 decision gate」的首版实现。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

DIGEST_PROMPT_VERSION = "layered-digest-deterministic-v1"
DIGEST_ENV = "NEUROVA_LAYERED_DIGEST"
MAX_DIGEST_CHARS = 600
_MAX_SCENE_SOURCES = 4
_MAX_PERSONA_SOURCES = 5
_MIN_SOURCE_CHARS = 6
_RAW_PREFIXES = ("用户:", "用户：", "助手:", "助手：")
_EXCLUDED_CATEGORIES = frozenset({"conversation"})


def layeredDigestEnabled() -> bool:
    """睡眠/空闲窗口摘要刷新开关（默认开；显式 0/off/false 关闭）。"""
    import os

    raw = (os.environ.get(DIGEST_ENV) or "1").strip().lower()
    return raw not in ("0", "false", "off", "no", "disabled")


def _clip(text: str, limit: int = MAX_DIGEST_CHARS) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 5)] + "…[截断]"


def _rowMeta(row: Dict[str, Any]) -> Dict[str, Any]:
    meta = row.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _isSourceRow(row: Dict[str, Any]) -> bool:
    if not isinstance(row, dict) or not row.get("id"):
        return False
    meta = _rowMeta(row)
    if meta.get("digest_layer"):
        return False
    if str(row.get("lifecycle_stage") or "").lower() == "forgotten":
        return False
    content = str(row.get("content") or "").strip()
    if len(content) < _MIN_SOURCE_CHARS:
        return False
    if content.startswith(_RAW_PREFIXES):
        return False
    return True


def _buildMeta(layer: str, key: str, sources: List[Dict[str, Any]], chatScope: str, nowIso: str) -> Dict[str, Any]:
    ids = [str(row.get("id") or "") for row in sources if row.get("id")]
    return {
        "digest_layer": layer,
        "digest_key": key,
        "digest_prompt_version": DIGEST_PROMPT_VERSION,
        "digest_sources": ids,
        "digest_generated_at": nowIso,
        "chat_scope": chatScope,
    }


def _upsertDigest(
    manager: Any,
    existingByKey: Dict[Tuple[str, str], Dict[str, Any]],
    *,
    layer: str,
    key: str,
    content: str,
    meta: Dict[str, Any],
) -> Tuple[bool, bool]:
    """返回 (created, updated)；同 key 已存在时仅内容/证据变化才 update。"""
    existing = existingByKey.get((layer, key))
    if existing:
        oldMeta = _rowMeta(existing)
        if (
            str(existing.get("content") or "") == content
            and oldMeta.get("digest_sources") == meta.get("digest_sources")
            and oldMeta.get("digest_prompt_version") == meta.get("digest_prompt_version")
        ):
            return False, False
        ok = manager.update_memory(str(existing.get("id") or ""), content=content, metadata=meta)
        return False, bool(ok)
    newId = manager.remember(
        content=content,
        category="reflection",
        memory_type="pattern",
        metadata=meta,
        origin="system",
    )
    return bool(newId), False


def synthesizeLayeredDigest(
    manager: Any,
    *,
    chat_scope: str = "direct",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """在当前请求作用域内合成 L2 场景与 L3 画像摘要（幂等；返回写入计数）。"""
    if manager is None or not hasattr(manager, "get_all_memories"):
        return {"scenesWritten": 0, "personaWritten": False, "created": 0, "updated": 0, "sources": 0}
    from neurova.core.turn_context import get_turn_chat_scope, set_turn_chat_scope

    previousChat = get_turn_chat_scope()
    set_turn_chat_scope(chat_scope)
    try:
        rows = manager.get_all_memories(scoped=True) or []
        nowIso = (now or datetime.now(timezone.utc)).isoformat()
        sources = [row for row in rows if _isSourceRow(row)]
        existingByKey: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for row in rows:
            meta = _rowMeta(row)
            layer = str(meta.get("digest_layer") or "")
            key = str(meta.get("digest_key") or "")
            if layer and key:
                existingByKey[(layer, key)] = row

        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for row in sources:
            category = str(row.get("category") or "general").strip() or "general"
            if category in _EXCLUDED_CATEGORIES:
                continue
            buckets.setdefault(category, []).append(row)

        entries: List[Tuple[str, str, str, Dict[str, Any]]] = []
        for category in sorted(buckets):
            members = buckets[category]
            if len(members) < 2:
                continue
            top = members[:_MAX_SCENE_SOURCES]
            text = _clip(
                f"场景[{category}]：" + "；".join(str(m.get("content") or "").strip() for m in top)
            )
            key = f"L2_scene:{category}"
            entries.append((
                "L2_scene", key, text,
                _buildMeta("L2_scene", key, top, chat_scope, nowIso),
            ))

        prefRows = buckets.get("user_preference") or []
        if prefRows:
            topPrefs = prefRows[:_MAX_PERSONA_SOURCES]
            text = _clip(
                "长期画像：" + "；".join(str(m.get("content") or "").strip() for m in topPrefs)
            )
            entries.append((
                "L3_persona", "L3_persona", text,
                _buildMeta("L3_persona", "L3_persona", topPrefs, chat_scope, nowIso),
            ))

        created = updated = scenesWritten = 0
        personaWritten = False
        for layer, key, content, meta in entries:
            wasCreated, wasUpdated = _upsertDigest(
                manager, existingByKey, layer=layer, key=key, content=content, meta=meta,
            )
            if wasCreated:
                created += 1
            if wasUpdated:
                updated += 1
            if layer == "L2_scene":
                scenesWritten += 1
            elif layer == "L3_persona":
                personaWritten = True
        if entries:
            logger.info(
                "分层摘要合成: layer(s)=%s created=%d updated=%d sources=%d",
                [f"{layer}:{key}" for layer, key, _, _ in entries], created, updated, len(sources),
            )
        return {
            "scenesWritten": scenesWritten,
            "personaWritten": personaWritten,
            "created": created,
            "updated": updated,
            "sources": len(sources),
        }
    finally:
        set_turn_chat_scope(previousChat)
