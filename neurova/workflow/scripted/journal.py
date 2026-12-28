"""脚本化工作流 journal（P3-14）：追加式 JSONL，重放/续跑的事实源。"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List

from neurova.core.atomic_io import path_lock


class WorkflowJournal:
    """每次脚本执行一个 JSONL（<data>/workflow_journals/<run_id>.jsonl）。"""

    def __init__(self, runId: str):
        from neurova.core.data_root import resolveDataPath

        safe = "".join(c for c in str(runId) if c.isalnum() or c in "-_") or "run"
        if len(safe) > 80:
            # 超长 runId 截掉中段名称，保留末尾 44 字符（_<秒>_<32位uuid>）——
            # 尾部唯一后缀不能因路径上限被切掉（W01）。
            safe = safe[: 80 - 44] + safe[-44:]
        self.runId = safe
        self.path = resolveDataPath("workflow_journals") / f"{safe}.jsonl"
        self._lock = threading.RLock()

    def append(self, row: Dict[str, Any]) -> None:
        """在路径锁内追加单行 JSONL；写失败向上抛，崩溃留下的半行由后续追加补齐。"""
        payload = (json.dumps(row, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        with self._lock, path_lock(self.path):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            needsSeparator = False
            try:
                with self.path.open("rb") as probe:
                    probe.seek(0, os.SEEK_END)
                    if probe.tell() > 0:
                        probe.seek(-1, os.SEEK_END)
                        needsSeparator = probe.read(1) != b"\n"
            except FileNotFoundError:
                needsSeparator = False
            with self.path.open("ab") as handle:
                if needsSeparator:
                    handle.write(b"\n")
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())

    def readRows(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        with path_lock(self.path):
            if not self.path.exists():
                return rows
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows
