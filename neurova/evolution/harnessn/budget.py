# -*- coding: utf-8 -*-
"""演化全局预算门（P5-1 的资源熔断件）。

单代预算由 EvolutionPolicy 管；这里管**跨代全局**：同一时间开着的金丝雀世代数、
当日累计墙钟/token 消耗。全部默认关闭（0=不限），配置后超限即拒绝开新代——
预算门拒绝也是诚实事实，写入 ``lastPipelineError``/状态读面，不伪装成“没候选”。

配置（env 显式值优先，均为 0/未设=关闭）：
- ``NEUROVA_EVOLUTION_MAX_CONCURRENT``：同时开窗的世代上限；
- ``NEUROVA_EVOLUTION_DAILY_TOKENS``：当日累计 token 上限；
- ``NEUROVA_EVOLUTION_DAILY_WALL_MS``：当日累计墙钟上限；
- ``NEUROVA_EVOLUTION_BUDGET``：落盘路径（缺省数据根 evolution/budget.json）。
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "BUDGET_LEDGER_ENV",
    "EvolutionBudgetGate",
    "get_shared_budget_gate",
    "reset_shared_budget_gate",
]

BUDGET_LEDGER_ENV = "NEUROVA_EVOLUTION_BUDGET"
MAX_CONCURRENT_ENV = "NEUROVA_EVOLUTION_MAX_CONCURRENT"
DAILY_TOKENS_ENV = "NEUROVA_EVOLUTION_DAILY_TOKENS"
DAILY_WALL_MS_ENV = "NEUROVA_EVOLUTION_DAILY_WALL_MS"

_GATES: Dict[str, "EvolutionBudgetGate"] = {}
_GATES_LOCK = threading.RLock()


def _envInt(name: str) -> int:
    raw = (os.environ.get(name) or "").strip()
    try:
        return max(0, int(raw)) if raw else 0
    except ValueError:
        return 0


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def _defaultPath() -> Path:
    from neurova.core.data_root import get_data_root

    return get_data_root() / "evolution" / "budget.json"


@dataclass
class EvolutionBudgetGate:
    """当日累计消耗 + 并发开窗上限的进程级预算门（可选落盘）。"""

    path: Optional[Path] = None
    maxConcurrent: int = 0
    maxDailyTokens: int = 0
    maxDailyWallMs: int = 0
    _day: str = field(default_factory=_today)
    _tokens: int = 0
    _wallMs: int = 0
    _blocked: int = 0
    _blockedBy: Dict[str, int] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self) -> None:
        self.path = Path(self.path) if self.path is not None else None
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("演化预算台账读取失败（按空账运行）: %s", exc)
            return
        if str(raw.get("day") or "") != _today():
            return  # 跨日归零：旧日消耗不拖新日
        self._tokens = max(0, int(raw.get("tokens") or 0))
        self._wallMs = max(0, int(raw.get("wall_ms") or 0))
        self._blocked = max(0, int(raw.get("blocked") or 0))
        self._blockedBy = {
            str(key): int(value)
            for key, value in (raw.get("blocked_by") or {}).items()
        }

    def _persist(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "day": self._day,
                        "tokens": self._tokens,
                        "wall_ms": self._wallMs,
                        "blocked": self._blocked,
                        "blocked_by": dict(self._blockedBy),
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, self.path)
        except OSError as exc:
            logger.warning("演化预算台账落盘失败（内存态继续）: %s", exc)

    def configured(self) -> bool:
        return bool(self.maxConcurrent or self.maxDailyTokens or self.maxDailyWallMs)

    def check(self, *, openCanaries: int) -> Tuple[bool, str]:
        """开新代前检查；返回 ``(allowed, reason)``，reason 空=放行。"""
        if not self.configured():
            return True, ""
        with self._lock:
            if self._day != _today():
                self._day = _today()
                self._tokens = 0
                self._wallMs = 0
            if self.maxConcurrent and openCanaries >= self.maxConcurrent:
                return False, (
                    f"并发世代预算已满：开窗世代 {openCanaries} ≥ 上限 "
                    f"{self.maxConcurrent}"
                )
            if self.maxDailyTokens and self._tokens >= self.maxDailyTokens:
                return False, (
                    f"当日 token 预算已用尽：{self._tokens} ≥ 上限 "
                    f"{self.maxDailyTokens}"
                )
            if self.maxDailyWallMs and self._wallMs >= self.maxDailyWallMs:
                return False, (
                    f"当日墙钟预算已用尽：{self._wallMs}ms ≥ 上限 "
                    f"{self.maxDailyWallMs}ms"
                )
            return True, ""

    def recordGeneration(self, *, tokens: int, wallMs: int) -> None:
        """记录一代实际消耗（预算门关闭时也记录，读面才有真实用量）。"""
        with self._lock:
            if self._day != _today():
                self._day = _today()
                self._tokens = 0
                self._wallMs = 0
            self._tokens += max(0, int(tokens))
            self._wallMs += max(0, int(wallMs))
            if self.configured():
                self._persist()

    def recordBlock(self, reason: str, *, kind: str = "budget_gate") -> None:
        """记录一次开代预算拒绝（按日累计；供 P6-1 调参证据）。"""
        with self._lock:
            if self._day != _today():
                self._day = _today()
                self._tokens = 0
                self._wallMs = 0
                self._blocked = 0
                self._blockedBy = {}
            self._blocked += 1
            key = str(kind or "budget_gate")
            self._blockedBy[key] = int(self._blockedBy.get(key, 0)) + 1
            self._persist()

    def readout(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "configured": self.configured(),
                "day": self._day,
                "tokens": self._tokens,
                "wall_ms": self._wallMs,
                "blocked": self._blocked,
                "blocked_by": dict(self._blockedBy),
                "max_concurrent": self.maxConcurrent,
                "max_daily_tokens": self.maxDailyTokens,
                "max_daily_wall_ms": self.maxDailyWallMs,
            }


def _buildGate() -> EvolutionBudgetGate:
    path = (os.environ.get(BUDGET_LEDGER_ENV) or "").strip()
    return EvolutionBudgetGate(
        path=Path(path) if path else _defaultPath(),
        maxConcurrent=_envInt(MAX_CONCURRENT_ENV),
        maxDailyTokens=_envInt(DAILY_TOKENS_ENV),
        maxDailyWallMs=_envInt(DAILY_WALL_MS_ENV),
    )


def get_shared_budget_gate() -> EvolutionBudgetGate:
    key = "|".join(
        (
            os.environ.get(BUDGET_LEDGER_ENV) or "",
            os.environ.get(MAX_CONCURRENT_ENV) or "",
            os.environ.get(DAILY_TOKENS_ENV) or "",
            os.environ.get(DAILY_WALL_MS_ENV) or "",
        )
    )
    with _GATES_LOCK:
        gate = _GATES.get(key)
        if gate is None:
            gate = _buildGate()
            _GATES[key] = gate
        return gate


def reset_shared_budget_gate() -> None:
    with _GATES_LOCK:
        _GATES.clear()
