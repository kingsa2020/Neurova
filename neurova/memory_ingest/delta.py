# -*- coding: utf-8 -*-
"""导入 delta 选择器：内容哈希按四元作用域分槽，plan 与 apply 共用。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, List, Sequence, Set, Tuple

from neurova.core.content_identity import normalized_key


def ingestContentHash(
    content: str, owner_user_id: str, agent_id: str = "default",
    neuser_id: str = "", chat_scope: str = "direct",
) -> str:
    scope = (
        str(agent_id or "default"),
        str(neuser_id or owner_user_id or "default"),
        str(owner_user_id or "default"),
        str(chat_scope or "direct"),
    )
    payload = "\0".join((*scope, normalized_key(content)))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def selectIngestRecords(
    records: Sequence[Any], existing_hashes: Iterable[str], *, owner_user_id: str,
    agent_id: str = "default", neuser_id: str = "", chat_scope: str = "direct",
) -> Tuple[List[Any], List[Any]]:
    seen: Set[str] = set(existing_hashes)
    new_records: List[Any] = []
    skipped_records: List[Any] = []
    for record in records:
        digest = ingestContentHash(
            record.content, owner_user_id, agent_id, neuser_id, chat_scope,
        )
        if digest in seen:
            skipped_records.append(record)
            continue
        seen.add(digest)
        new_records.append(record)
    return new_records, skipped_records


def readPersistedIngestHashes(
    db_path: str, *, agent_id: str = "default", owner_user_id: str = "",
    neuser_id: str = "default", user_id: str = "default", chat_scope: str = "direct",
) -> Set[str]:
    """只读持久库；文件不存在时返回空集，不建库、不迁移。"""
    from neurova.collaboration.memory_scope import scope_from_metadata
    from neurova.cognitive_layers.memory_layer.persist_landing import persistCompanionPath

    path = Path(persistCompanionPath(str(db_path)))
    if not path.is_file():
        return set()
    owner = str(owner_user_id or "").strip()
    scope_neuser = str(neuser_id or owner or "default")
    scope_user = owner or str(user_id or "default")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT content, metadata FROM memories"
            " WHERE agent_id=? AND neuser_id=? AND user_id=?",
            (agent_id, scope_neuser, scope_user),
        )
        hashes = set()
        for content, rawMetadata in rows:
            try:
                metadata = json.loads(rawMetadata or "{}")
            except (TypeError, ValueError):
                continue
            if scope_from_metadata(metadata) != str(chat_scope or "direct"):
                continue
            hashes.add(ingestContentHash(
                str(content or ""), scope_user, agent_id, scope_neuser, chat_scope,
            ))
        return hashes
    finally:
        conn.close()
