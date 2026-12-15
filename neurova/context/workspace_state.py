# -*- coding: utf-8 -*-
"""P2-A WorkspaceState v1：context_pool 之上的只读稳定投影。

不新建存储、不另起淘汰：条目仍由 `ContextPool` 归档与回收；本模块只把
池条目投影成带 `source/confidence/evidenceState/validAt/stability` 的视图，
并标出同键冲突。上下文编排只读 `stable` 段，provisional 段留给澄清/补证。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Mapping, Sequence

STABLE_MIN_CONFIDENCE = 0.5
EVIDENCED = "evidenced"


@dataclass(frozen=True)
class WorkspaceEntry:
    key: str
    content: str
    source: str
    confidence: float
    evidenceState: str
    validAt: str
    stability: str
    hash: str

    def toDict(self) -> Dict[str, Any]:
        return asdict(self)


def _project(entry: Any) -> WorkspaceEntry:
    metadata = getattr(entry, "metadata", None) or {}
    if not isinstance(metadata, Mapping):
        metadata = {}
    confidence = float(metadata.get("confidence") or 0.0)
    evidenceState = str(metadata.get("evidence_state") or "unevidenced")
    validAt = str(metadata.get("valid_at") or "")
    if not validAt:
        createdAt = getattr(entry, "created_at", None)
        validAt = createdAt.isoformat() if hasattr(createdAt, "isoformat") else ""
    source = getattr(entry, "source", "")
    sourceValue = str(getattr(source, "value", source) or "")
    rawHash = str(getattr(entry, "hash", "") or "")
    key = str(
        metadata.get("workspace_key")
        or metadata.get("fact_key")
        or rawHash[:16]
    )
    stable = evidenceState == EVIDENCED and confidence >= STABLE_MIN_CONFIDENCE
    return WorkspaceEntry(
        key=key,
        content=str(getattr(entry, "content", "") or ""),
        source=sourceValue,
        confidence=confidence,
        evidenceState=evidenceState,
        validAt=validAt,
        stability="stable" if stable else "provisional",
        hash=rawHash,
    )


def detectWorkspaceConflicts(
    entries: Sequence[WorkspaceEntry],
) -> List[Dict[str, Any]]:
    """同 workspace_key 出现不同内容即为冲突；无显式键的条目不会误报。"""
    grouped: Dict[str, List[WorkspaceEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry.key, []).append(entry)
    conflicts: List[Dict[str, Any]] = []
    for key, rows in grouped.items():
        contents = {row.content for row in rows if row.content}
        if len(contents) <= 1:
            continue
        conflicts.append({
            "key": key,
            "contents": [
                {"content": row.content, "source": row.source, "hash": row.hash}
                for row in rows if row.content
            ],
            "sources": sorted({row.source for row in rows if row.source}),
        })
    return conflicts


def buildWorkspaceView(
    pool: Any,
    *,
    sessionId: str = "",
    limit: int = 50,
) -> Dict[str, Any]:
    """从池读侧构建稳定投影；只读、不改池、不判胜负。"""
    queryArgs: Dict[str, Any] = {"limit": max(1, int(limit))}
    if sessionId:
        queryArgs["session_id"] = sessionId
    rows = pool.query(**queryArgs)
    entries = [_project(row) for row in rows]
    stable = [entry.toDict() for entry in entries if entry.stability == "stable"]
    provisional = [entry.toDict() for entry in entries if entry.stability != "stable"]
    return {
        "entries": [entry.toDict() for entry in entries],
        "stable": stable,
        "provisional": provisional,
        "conflicts": detectWorkspaceConflicts(entries),
        "source": "context_pool",
        "readonly": True,
    }


def stableWorkspaceLines(
    view: Mapping[str, Any], *, excludeHashes: Sequence[str] = ()
) -> List[str]:
    """稳定段 → 可注入行；已注入哈希跳过（不重复喂同一条池条目）。"""
    excluded = {str(item) for item in (excludeHashes or ())}
    lines: List[str] = []
    for entry in view.get("stable") or []:
        if str(entry.get("hash") or "") in excluded:
            continue
        content = str(entry.get("content") or "").strip()
        if content:
            lines.append("[工作区] %s" % content)
    return lines


__all__ = [
    "STABLE_MIN_CONFIDENCE",
    "WorkspaceEntry",
    "buildWorkspaceView",
    "detectWorkspaceConflicts",
    "stableWorkspaceLines",
]
