# -*- coding: utf-8 -*-
"""B-7：轨迹索引改「快照 + 增量日志」落盘，消除每次保存全量重写 index.json 的写放大。"""
from __future__ import annotations

import json
from pathlib import Path

from neurova.core.trace_models import TrajectoryEventType
from neurova.core.trace_recorder import TrajectoryRecorder


def _prepare(tmp_path):
    recorder = TrajectoryRecorder()
    recorder.set_storage_dir(str(tmp_path / "trajectories"))
    recorder._enabled = True
    recorder._auto_save = False
    return recorder


def _saveOne(recorder, tag):
    trace_id = recorder.start_trace(session_id=f"s-{tag}", agent_id="a-b7", user_id="u-b7")
    span_id = recorder.start_span(trace_id, "op", "tool")
    recorder.record_event(trace_id, TrajectoryEventType.USER_INPUT, {"text": tag}, span_id=span_id)
    saved = recorder.save_trace(trace_id)
    recorder.end_trace(trace_id)
    assert saved
    return trace_id


def testSaveAppendsJournalInsteadOfRewritingSnapshot(tmp_path):
    recorder = _prepare(tmp_path)
    root = Path(recorder._storage_dir)
    first = _saveOne(recorder, "one")
    snapshot_before = (
        (root / "index.json").read_text(encoding="utf-8")
        if (root / "index.json").exists()
        else None
    )
    second = _saveOne(recorder, "two")

    journal = root / "index.jsonl"
    assert journal.exists(), "保存应追加增量索引日志"
    lines = [line for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert all(json.loads(line)["op"] == "upsert" for line in lines)
    if snapshot_before is not None:
        assert (root / "index.json").read_text(encoding="utf-8") == snapshot_before, (
            "未到压缩阈值不应全量重写快照"
        )

    recorder.set_storage_dir(str(root))
    assert sorted(item["trace_id"] for item in recorder._saved_traces) == sorted([first, second])


def testJournalReplayAfterRestartKeepsUpdatesAndDeletes(tmp_path):
    recorder = _prepare(tmp_path)
    first = _saveOne(recorder, "one")
    second = _saveOne(recorder, "two")
    assert recorder.delete_trace(first) is True

    # 模拟进程重启：同一目录重新装载索引状态（快照缺失时完全靠日志重放）
    recorder.set_storage_dir(str(tmp_path / "trajectories"))
    ids = {item["trace_id"] for item in recorder._saved_traces}
    assert ids == {second}
    assert recorder.load_trace(first) is None
    assert recorder.load_trace(second) is not None

    journal = Path(recorder._storage_dir) / "index.jsonl"
    ops = [
        json.loads(line)["op"]
        for line in journal.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert ops == ["upsert", "upsert", "delete"]


def testJournalCompactsIntoAtomicSnapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(TrajectoryRecorder, "_INDEX_JOURNAL_COMPACT_LINES", 3, raising=False)
    recorder = _prepare(tmp_path)
    ids = [_saveOne(recorder, str(i)) for i in range(3)]

    root = Path(recorder._storage_dir)
    snapshot = json.loads((root / "index.json").read_text(encoding="utf-8"))
    assert sorted(item["trace_id"] for item in snapshot) == sorted(ids)
    assert not (root / "index.json.tmp").exists(), "快照必须原子替换，不留临时文件"
    journal = root / "index.jsonl"
    remaining = (
        [line for line in journal.read_text(encoding="utf-8").splitlines() if line.strip()]
        if journal.exists()
        else []
    )
    assert remaining == [], "压缩后日志应清空"

    fourth = _saveOne(recorder, "3")
    recorder.set_storage_dir(str(root))
    assert sorted(item["trace_id"] for item in recorder._saved_traces) == sorted(ids + [fourth])


def testLegacyIndexJsonStillLoadsAndContinuesWithJournal(tmp_path):
    root = tmp_path / "trajectories"
    root.mkdir(parents=True)
    legacy_entry = {
        "trace_id": "legacy-1",
        "file_path": str(root / "legacy.json"),
        "user_id": "u-b7",
        "agent_id": "a-b7",
        "session_id": "s-legacy",
        "created_at": 1.0,
    }
    (root / "index.json").write_text(json.dumps([legacy_entry]), encoding="utf-8")

    recorder = _prepare(tmp_path)
    assert [item["trace_id"] for item in recorder._saved_traces] == ["legacy-1"]
    second = _saveOne(recorder, "new")
    recorder.set_storage_dir(str(root))
    assert sorted(item["trace_id"] for item in recorder._saved_traces) == sorted(["legacy-1", second])
