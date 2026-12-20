# -*- coding: utf-8 -*-
"""记忆操作 dry-run 预览（HS-17）：只读、不落状态、不存原文。

- 写入准入 dry-run：复用 `memory_admission.decideMemoryWrite` 单源，同一输入给出与真实
  写入一致的 action（allow/redact/pending/block），不排队、不写库、不写审计/操作账本；
- 刷新 dry-run：`previewStandingRefresh` 只读计算常驻答案刷新计划（would_write/
  would_skip/would_rewrite_retracted），不写 standing_answers / 版本表；
- 开关 ``NEUROVA_MEMORY_DRYRUN`` 未设即 on（显式 0/false/off/no/disabled 关闭）。
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from neurova.memory_admission import decideMemoryWrite

DRYRUN_ENV = "NEUROVA_MEMORY_DRYRUN"
_OFF_VALUES = ("0", "false", "off", "no", "disabled")

_ACTION_OUTCOME = {
    "allow": "ok",
    "redact": "ok",
    "pending": "skipped",
    "block": "failed",
}
_ACTION_REASON = {
    "allow": "admission_allow",
    "redact": "sensitive_redacted",
    "pending": "high_risk_pii_pending",
    "block": "sensitive_blocked",
}


def dryRunEnabled() -> bool:
    raw = str(os.environ.get(DRYRUN_ENV, "") or "").strip().lower()
    if not raw:
        return True
    return raw not in _OFF_VALUES


def previewWriteAdmission(
    content: Any, *, origin: str = "dry_run", scope: Optional[tuple] = None,
) -> Dict[str, Any]:
    """写入准入 dry-run：与真实写入共用 decideMemoryWrite，不产生任何副作用。"""
    decision = decideMemoryWrite(content, origin=origin, scope=scope)
    action = str(decision.action)
    hit = decision.hit
    reason = _ACTION_REASON.get(action, "admission_unknown")
    if hit is not None and action in ("redact", "pending", "block"):
        reason = f"{reason}:{hit.ruleName}"
    return {
        "operation": "write",
        "dry_run": True,
        "action": action,
        "outcome": _ACTION_OUTCOME.get(action, "failed"),
        "would_store": action in ("allow", "redact"),
        "reason": reason,
        "rule": str(getattr(hit, "ruleName", "") or "") if hit is not None else "",
        "fingerprint": str(getattr(hit, "fingerprint", "") or "") if hit is not None else "",
        "sensitive": hit is not None,
    }


def previewStandingRefresh(
    manager: Any, *, chat_scope: str = "direct",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """常驻答案刷新 dry-run：只读计划，不写主表/版本表/操作账本/审计。"""
    from neurova.cognitive_layers.memory_layer import standing_answers as sa

    scope = sa._scope(manager, chat_scope)
    if scope is None:
        return {
            "operation": "refresh",
            "dry_run": True,
            "scope": None,
            "would_write": [],
            "would_skip": [],
            "would_rewrite_retracted": [],
            "reason": "invalid_scope",
        }
    conn = sa._persist_conn(manager)
    memories = list(sa._memoriesInScope(manager, scope).values())
    byTopic = sa._groupRefreshTopics(memories)
    wouldWrite = []
    wouldSkip = []
    wouldRewrite = []
    for topic, members in byTopic.items():
        evidenceIds = [str(getattr(m, "id", "") or "") for m in members[:8]]
        existing = None
        if conn is not None:
            try:
                existing = sa._getStandingRow(conn, scope, topic)
            except Exception:  # noqa: BLE001 - 只读预览失败按不存在处理
                existing = None
        if existing is not None and existing.get("answer"):
            oldIds = [str(item) for item in (existing.get("based_on") or [])]
            if oldIds == evidenceIds:
                health = sa._retractionStateForBasedOn(
                    sa._memoriesInScope(manager, scope), oldIds,
                )
                if health.get("retracted"):
                    wouldRewrite.append(topic)
                else:
                    wouldSkip.append(topic)
                continue
        wouldWrite.append(topic)
        if len(wouldWrite) >= sa.REFRESH_MAX_MEMORIES:
            break
    hasChanges = bool(wouldWrite or wouldRewrite)
    return {
        "operation": "refresh",
        "dry_run": True,
        "scope": list(scope),
        "would_write": wouldWrite,
        "would_skip": wouldSkip,
        "would_rewrite_retracted": wouldRewrite,
        "reason": "ok" if hasChanges else "no_changes",
        "checked_at": (now or datetime.now(timezone.utc)).isoformat(),
    }