# -*- coding: utf-8 -*-
"""执行体能力画像台账（P4-2 前置件）。

按外部执行体（neuacp 成员 / 编码 agent）记录历史候选结局，给出 Laplace
平滑存活率与门禁通过率。画像是**观测对象**：只影响候选排序/派活权重，
不自动淘汰执行体（设计文档 §3.3 纪律）。

落盘路径由 ``NEUROVA_EXECUTOR_CAPABILITY`` 指定；未配置时落数据根
``evolution/executor_capability.json``。原子写 + RLock；条目有界，防长期
运行无界增长。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "CAPABILITY_LEDGER_ENV",
    "ExecutorCapability",
    "ExecutorCapabilityLedger",
    "get_shared_capability_ledger",
    "reset_shared_capability_ledger",
]

#: 能力台账路径注入（测试/多实例隔离）。
CAPABILITY_LEDGER_ENV = "NEUROVA_EXECUTOR_CAPABILITY"

#: 条目上限：只保留最近活跃的执行体画像。
MAX_EXECUTORS = 500

_LEDGERS: Dict[str, "ExecutorCapabilityLedger"] = {}
_LEDGERS_LOCK = threading.RLock()


def _utcNowIso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _defaultPath() -> Path:
    from neurova.core.data_root import get_data_root

    return get_data_root() / "evolution" / "executor_capability.json"


@dataclass
class ExecutorCapability:
    """单个执行体的历史结局画像（attempts = survived + failed）。"""

    executorId: str
    attempts: int = 0
    survived: int = 0
    sources: Dict[str, int] = field(default_factory=dict)
    lastOutcomeAt: str = ""

    @property
    def survivalRate(self) -> float:
        """Laplace 平滑存活率：新执行体无证据时不冒充 100%。"""
        return round((self.survived + 1.0) / (self.attempts + 2.0), 6)

    def toDict(self) -> Dict[str, Any]:
        return {
            "executor_id": self.executorId,
            "attempts": self.attempts,
            "survived": self.survived,
            "failed": max(0, self.attempts - self.survived),
            "survival_rate": self.survivalRate,
            "sources": dict(self.sources),
            "last_outcome_at": self.lastOutcomeAt,
        }

    @classmethod
    def fromDict(cls, raw: Dict[str, Any]) -> "ExecutorCapability":
        return cls(
            executorId=str(raw.get("executor_id") or ""),
            attempts=max(0, int(raw.get("attempts") or 0)),
            survived=max(0, int(raw.get("survived") or 0)),
            sources={
                str(key): int(value)
                for key, value in (raw.get("sources") or {}).items()
            },
            lastOutcomeAt=str(raw.get("last_outcome_at") or ""),
        )


class ExecutorCapabilityLedger:
    """按执行体累计结局的进程内台账（可选落盘）。"""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = Path(path) if path is not None else None
        self._entries: Dict[str, ExecutorCapability] = {}
        self._lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        if self._path is None or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("执行体能力台账读取失败（按空账运行）: %s", exc)
            return
        for item in raw.get("executors") or []:
            if not isinstance(item, dict):
                continue
            entry = ExecutorCapability.fromDict(item)
            if entry.executorId:
                self._entries[entry.executorId] = entry

    def _persist(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "updated_at": _utcNowIso(),
                "executors": [
                    entry.toDict()
                    for entry in sorted(
                        self._entries.values(),
                        key=lambda item: (item.attempts, item.lastOutcomeAt),
                        reverse=True,
                    )[:MAX_EXECUTORS]
                ],
            }
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            os.replace(tmp, self._path)
        except OSError as exc:
            logger.warning("执行体能力台账落盘失败（内存态继续）: %s", exc)

    def recordOutcome(
        self, executorId: str, *, survived: bool, source: str = "external"
    ) -> Optional[ExecutorCapability]:
        """记录一次候选结局；执行体 id 为空时返回 None（不造匿名画像）。"""
        key = str(executorId or "").strip()
        if not key:
            return None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = ExecutorCapability(executorId=key)
                self._entries[key] = entry
            entry.attempts += 1
            if survived:
                entry.survived += 1
            entry.sources[source] = int(entry.sources.get(source, 0)) + 1
            entry.lastOutcomeAt = _utcNowIso()
            if len(self._entries) > MAX_EXECUTORS:
                oldest = min(
                    self._entries.values(),
                    key=lambda item: item.lastOutcomeAt or "",
                )
                self._entries.pop(oldest.executorId, None)
            self._persist()
            return entry

    def score(self, executorId: str) -> float:
        """执行体排序分（Laplace 存活率）；未知执行体返回 0.5 中性值。"""
        with self._lock:
            entry = self._entries.get(str(executorId or ""))
            return entry.survivalRate if entry is not None else 0.5

    def rank(self, executorIds: List[str]) -> List[str]:
        """按画像分降序（同分按 attempts 降序，再按 id 稳定序）。"""
        with self._lock:
            def key(executorId: str):
                entry = self._entries.get(str(executorId or ""))
                return (
                    -(entry.survivalRate if entry is not None else 0.5),
                    -(entry.attempts if entry is not None else 0),
                    str(executorId),
                )

            return sorted([str(item) for item in executorIds], key=key)

    def readout(self, limit: int = 20) -> List[Dict[str, Any]]:
        """能力画像读面（按存活率/样本量排序，截断 limit）。"""
        with self._lock:
            entries = sorted(
                self._entries.values(),
                key=lambda item: (item.survivalRate, item.attempts),
                reverse=True,
            )
            return [entry.toDict() for entry in entries[: max(0, int(limit))]]


def _resolvePath() -> Optional[Path]:
    injected = (os.environ.get(CAPABILITY_LEDGER_ENV) or "").strip()
    if injected:
        return Path(injected)
    try:
        return _defaultPath()
    except Exception as exc:  # noqa: BLE001 - 数据根不可解析时纯内存运行
        logger.warning("执行体能力台账路径解析失败（纯内存）: %s", exc)
        return None


def get_shared_capability_ledger() -> ExecutorCapabilityLedger:
    """进程级共享能力台账（按 env 路径分键）。"""
    key = (os.environ.get(CAPABILITY_LEDGER_ENV) or "").strip()
    with _LEDGERS_LOCK:
        ledger = _LEDGERS.get(key)
        if ledger is None:
            ledger = ExecutorCapabilityLedger(_resolvePath())
            _LEDGERS[key] = ledger
        return ledger


def reset_shared_capability_ledger() -> None:
    """测试隔离：丢弃进程级缓存（下次按 env 重建）。"""
    with _LEDGERS_LOCK:
        _LEDGERS.clear()
