# -*- coding: utf-8 -*-
"""P2-A 工作区冲突台账（JSONL）：同键异内容的检测结果落账，不存原文。

`detectWorkspaceConflicts` 是唯一检测口径；本模块只做持久化与读取。
台账记录 key、内容哈希、来源与首次检测时间，不落原文——原文仍在
context_pool，需要时从 `GET /context/workspace` 的只读投影读取。
同一会话同一冲突幂等：按 `(sessionId, key, sorted hashes)` 去重。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

_LEDGER_PARTS = ("context", "workspace_conflicts.jsonl")


def _nowIso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _defaultPath() -> str:
    from neurova.core.data_root import dataPath

    return dataPath(*_LEDGER_PARTS)


def _conflictId(sessionId: str, key: str, hashes: Sequence[str]) -> str:
    """冲突台账的**幂等键**（非口令/签名/完整性用途的哈希）。

    用 SHA256 而非 SHA1：知识面里这条曾被 CodeQL `py/weak-sensitive-data-hashing`
    判为弱敏感哈希（它把 "id" 当敏感数据），即便只是内容定址也不留弱算法。
    截断 12 位（48 bit）与旧实现同宽；算法切换会让同一冲突换 id，故装配侧
    另按「会话+key+内容哈希」签名去重（见 recordWorkspaceConflicts），旧行不会
    与新行各记一条。
    """
    raw = "%s|%s|%s" % (
        str(sessionId or ""), str(key or ""), ",".join(sorted(hashes)),
    )
    return "wsc_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def loadWorkspaceConflicts(
    path: Any = None, *, sessionId: str = "", limit: int = 100
) -> List[Dict[str, Any]]:
    """读台账（最新在前）；`sessionId` 非空时只看该会话。"""
    target = Path(path) if path is not None else Path(_defaultPath())
    if not target.exists():
        return []
    rows: List[Dict[str, Any]] = []
    session = str(sessionId or "")
    for lineNumber, line in enumerate(
        target.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(
                "工作区冲突台账第 %s 行不是合法 JSON: %s" % (lineNumber, exc)
            ) from exc
        if not isinstance(row, dict):
            raise ValueError("工作区冲突台账第 %s 行不是对象" % lineNumber)
        if session and str(row.get("sessionId") or "") != session:
            continue
        rows.append(row)
    rows.reverse()
    return rows[: max(0, int(limit))]


def recordWorkspaceConflicts(
    conflicts: Sequence[Mapping[str, Any]],
    *,
    sessionId: str = "",
    path: Any = None,
) -> List[Dict[str, Any]]:
    """把检测到的冲突落账；同会话同 key 同内容哈希幂等。返回本次新增行。"""
    target = Path(path) if path is not None else Path(_defaultPath())
    existingRows = loadWorkspaceConflicts(target, limit=1_000_000)
    existing = {str(row.get("conflictId") or "") for row in existingRows}
    # 内容签名去重：哈希算法切换（或将来再换）时，旧算法的既有行不会被重复记一遍。
    existingSignatures = {
        (
            str(row.get("sessionId") or ""),
            str(row.get("key") or ""),
            tuple(sorted(str(h) for h in (row.get("contentHashes") or []))),
        )
        for row in existingRows
    }
    inserted: List[Dict[str, Any]] = []
    for conflict in conflicts:
        key = str(conflict.get("key") or "").strip()
        if not key:
            continue
        hashes = sorted({
            str(item.get("hash") or "")
            for item in (conflict.get("contents") or [])
            if str(item.get("hash") or "")
        })
        conflictId = _conflictId(sessionId, key, hashes)
        signature = (str(sessionId or ""), key, tuple(hashes))
        if conflictId in existing or signature in existingSignatures:
            continue
        row = {
            "conflictId": conflictId,
            "sessionId": str(sessionId or ""),
            "key": key,
            "contentHashes": hashes,
            "sources": sorted({
                str(source) for source in (conflict.get("sources") or [])
                if str(source)
            }),
            "detectedAt": _nowIso(),
        }
        existing.add(conflictId)
        existingSignatures.add(signature)
        inserted.append(row)
    if inserted:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            for row in inserted:
                handle.write(
                    json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                )
    return inserted


__all__ = [
    "loadWorkspaceConflicts",
    "recordWorkspaceConflicts",
]
