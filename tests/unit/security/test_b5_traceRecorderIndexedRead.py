# -*- coding: utf-8 -*-
"""B5：轨迹 load/list 必须走 _saved_traces 索引，不得全树 rglob/iterdir 扫盘。"""
from __future__ import annotations

from pathlib import Path

from neurova.core.trace_models import TrajectoryEventType
from neurova.core.trace_recorder import TrajectoryRecorder


def testLoadAndListUseSavedTracesIndexWithoutDirectoryScan(tmp_path, monkeypatch):
    recorder = TrajectoryRecorder()
    recorder.set_storage_dir(str(tmp_path / "trajectories"))
    recorder._enabled = True
    recorder._auto_save = False
    trace_id = recorder.start_trace(
        session_id="s-index", agent_id="a-index", user_id="u-index"
    )
    span_id = recorder.start_span(trace_id, "op", "tool")
    recorder.record_event(trace_id, TrajectoryEventType.USER_INPUT, {"text": "hi"}, span_id=span_id)
    saved_path = recorder.save_trace(trace_id)
    recorder.end_trace(trace_id)
    assert saved_path

    def _boom(*args, **kwargs):
        raise AssertionError("已建索引时 load/list 不应全树扫描磁盘")

    monkeypatch.setattr(Path, "rglob", _boom)
    monkeypatch.setattr(Path, "iterdir", _boom)

    loaded = recorder.load_trace(trace_id, user_id="u-index")
    assert loaded is not None and loaded.trace_id == trace_id
    listed = recorder.list_traces(user_id="u-index", limit=10)
    assert any(item["trace_id"] == trace_id for item in listed)
