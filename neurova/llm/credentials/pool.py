# -*- coding: utf-8 -*-
"""S2 凭据选号（方案 §6）：粘性优先 → 跳过封禁/停用 → 优先级/份额。

选号不读调用方猜测：候选 = 服务商凭据池中启用的凭据；
sticky_id 命中且未封禁时直接返回（保提示缓存）；全部被封返回 None，
由调用方按等待窗/换模/停机收尾（不 fail-open 到被封首号）。
本地用量估算只作相对排序（请求次数），不冒充账单口径。
"""
from __future__ import annotations

import threading
from typing import Dict, Optional, Sequence

from neurova.llm.credentials.blocks import CredentialBlockStore


_usage_lock = threading.RLock()
_usage_counts: Dict[str, int] = {}


def recordCredentialUse(provider_id: str, credential_id: str) -> None:
    with _usage_lock:
        key = f"{provider_id}:{credential_id}"
        _usage_counts[key] = _usage_counts.get(key, 0) + 1


def resetCredentialUsage() -> None:
    with _usage_lock:
        _usage_counts.clear()


def _useCount(provider_id: str, credential_id: str) -> int:
    with _usage_lock:
        return _usage_counts.get(f"{provider_id}:{credential_id}", 0)


def selectCredential(provider_id: str, credentials: Sequence,
                     store: CredentialBlockStore, model_id: Optional[str] = None,
                     sticky_id: Optional[str] = None):
    """池内选一条可用凭据；无可用返回 None。

    排序：粘性（未封时）> priority 高 > 本地用量低 > weight（0 仅兜底沉底）。
    """
    enabled = [c for c in (credentials or []) if getattr(c, "enabled", True)]
    if not enabled:
        return None

    def free(cred) -> bool:
        return not store.isBlocked(provider_id, cred.credential_id, "", model_id=model_id)

    if sticky_id:
        sticky = next((c for c in enabled if c.credential_id == sticky_id), None)
        if sticky is not None and free(sticky):
            return sticky

    free_pool = [c for c in enabled if free(c)]
    if not free_pool:
        return None

    def sort_key(c):
        weight = float(getattr(c, "weight", 1.0) or 0.0)
        # weight=0 仅兜底：沉到真实份额之后（但真无其他候选时仍可用）
        return (
            1 if weight <= 0 else 0,
            -int(getattr(c, "priority", 0) or 0),
            _useCount(provider_id, c.credential_id),
        )

    free_pool.sort(key=sort_key)
    return free_pool[0]


def earliestUnblockMs(provider_id: str, credentials: Sequence,
                      store: CredentialBlockStore, model_id: Optional[str] = None) -> Optional[int]:
    enabled_ids = [c.credential_id for c in (credentials or []) if getattr(c, "enabled", True)]
    return store.earliestUnblockMs(provider_id, enabled_ids, model_id=model_id)
