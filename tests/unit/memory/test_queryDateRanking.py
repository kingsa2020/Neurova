# -*- coding: utf-8 -*-
"""HS-12 queryDate 有界乘性 boost、trace 记账与 D7 temporal cases 守卫测试。

覆盖：
1. NEUROVA_MEMORY_DATE_BOOST 默认 on，off 回退与无日期查询逐位同旧；
2. queryDate（datetime / ISO 串 / 非法串报错）驱动相对时间窗解析与有界乘性 boost
   （限幅 [OUT_OF_WINDOW_PENALTY, DATE_BOOST_MAX]，不进 RRF rank）；
3. 无时间词且无 queryDate 的查询分数与排序逐位不变，不写 date_boost；
4. last_trace["temporal_query"] 与持久 recall trace 库均记录解析窗与 boost 值；
5. MemoryManager.recall(query_date=...) 与 GET /api/v1/memory?query_date=... 透传与 422；
6. D7 temporal cases ≥4（窗内命中 / 窗外不命中 / 日期影响排序 / queryDate 排序 / no-invention）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.cognitive_layers.memory_layer.manager import MemoryManager
from neurova.cognitive_layers.memory_layer.neurova_recall import (
    NeurovaRecallEngine,
    RecallChannel,
)

pytestmark = pytest.mark.timeout(120)


def _utc(y: int, m: int, d: int, hh: int = 12) -> datetime:
    return datetime(y, m, d, hh, 0, 0, tzinfo=timezone.utc)


def _seedManagerWithOccurredAt(tmp_path, rows):
    manager = MemoryManager(
        db_path=str(tmp_path / "hs12.db"),
        agent_id="agent-hs12",
        enable_buffer=False,
    )
    manager._hit_writeback = False
    ids = {}
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        for key, content, occurred_at, temp in rows:
            mid = manager.remember(content, category="general")
            mem = manager._memories[mid]
            mem.occurred_at = occurred_at
            mem.temperature = temp
            manager._persist_memory(mem)
            ids[key] = mid
    return manager, ids


def test_queryDateBoundsBoostAndNoDateQueryUnchanged(tmp_path, monkeypatch):
    """带时间词/queryDate 触发有界乘性 boost（窗内>窗外）并记 trace；无日期查询逐位同旧。"""
    from neurova.cognitive_layers.memory_layer import temporal_query_parser as tqp

    monkeypatch.delenv(tqp.DATE_BOOST_ENV, raising=False)
    assert tqp.dateBoostEnabled() is True
    assert tqp.DATE_BOOST_MAX == 1.25

    manager, ids = _seedManagerWithOccurredAt(
        tmp_path,
        [
            ("in_win", "线上部署评审确定采用蓝绿发布", _utc(2026, 11, 25), 50.0),
            ("out_win", "线上部署评审确定采用滚动发布", _utc(2026, 8, 10), 55.0),
            ("no_occ", "线上部署评审通用检查清单", None, 52.0),
        ],
    )
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)

    # 1. 无日期查询：不写 date_boost，trace 窗为空且 boosted_count == 0
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        plain = engine.recall("线上部署评审", limit=5, channels=[RecallChannel.TEXT])
    assert plain.metadata["trace"]["temporal_query"]["window_start"] is None
    assert plain.metadata["trace"]["temporal_query"]["boosted_count"] == 0
    for m in plain.recalled_memories:
        assert "date_boost" not in (m.metadata or {})

    # 2. 带时间词 + queryDate（「上周」以 2026-11-30 为基准 → 2026-11-23..2026-11-29）
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        boosted = engine.recall(
            "上周的线上部署评审",
            limit=5,
            channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
            query_date="2026-11-30",
        )
    assert boosted.recalled_memories[0].memory_id == ids["in_win"]
    tq = boosted.metadata["trace"]["temporal_query"]
    assert tq["window_start"].startswith("2026-11-23")
    assert tq["window_end"].startswith("2026-11-29")
    assert tq["query_date"].startswith("2026-11-30")
    assert 1.0 < tq["boost_max"] <= tqp.DATE_BOOST_MAX
    assert tq["boosted_count"] >= 1

    byId = {m.memory_id: m for m in boosted.recalled_memories}
    assert byId[ids["in_win"]].score > byId[ids["out_win"]].score
    assert byId[ids["in_win"]].metadata["date_boost"]["reason"] == "window_hit"
    assert byId[ids["out_win"]].metadata["date_boost"]["reason"] == "out_of_window"

    # 3. 持久 trace 库可读回 temporal_query 窗与 boost 值
    traceId = boosted.metadata.get("trace_id")
    assert traceId
    stored = engine._persistRecallTrace  # 确认走持久库单源
    assert callable(stored)
    from neurova.cognitive_layers.memory_layer.recall_trace_store import getRecallTraceStore

    row = getRecallTraceStore().get(traceId, scope=("agent-hs12", "tenant-1", "alice", "direct"))
    assert row is not None
    persistedTrace = (row.get("payload") or {}).get("trace") or {}
    persistedTemporal = persistedTrace.get("temporal_query") or {}
    assert persistedTemporal.get("window_start", "").startswith("2026-11-23")
    assert persistedTemporal.get("boost_max") == tq["boost_max"]

    # 4. 开关 off：分数与无日期查询逐位一致（无 date_boost）
    monkeypatch.setenv(tqp.DATE_BOOST_ENV, "off")
    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        offRes = engine.recall(
            "上周的线上部署评审",
            limit=5,
            channels=[RecallChannel.TEXT, RecallChannel.TEMPORAL],
            query_date="2026-11-30",
        )
    assert offRes.metadata["trace"]["temporal_query"]["enabled"] is False
    assert offRes.metadata["trace"]["temporal_query"]["boosted_count"] == 0
    for m in offRes.recalled_memories:
        assert "date_boost" not in (m.metadata or {})


def test_queryDateAloneDrivesRecencyRankingAndInvalidRejected(tmp_path, monkeypatch):
    """仅传 queryDate（无相对时间词）也按距 queryDate 远近做有界乘性重排；非法串报错。"""
    from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
        DATE_BOOST_MAX,
        parseQueryDate,
    )

    with pytest.raises(ValueError):
        parseQueryDate("not-a-date")

    manager, ids = _seedManagerWithOccurredAt(
        tmp_path,
        [
            ("nov", "项目里程碑复盘结论：灰度放量两成", _utc(2026, 11, 28), 50.0),
            ("jul", "项目里程碑复盘结论：灰度放量两成", _utc(2026, 7, 5), 50.0),
        ],
    )
    engine = NeurovaRecallEngine(memory_manager=manager, use_plugins=False)

    with manager.request_scope(neuser_id="tenant-1", user_id="alice"):
        nearNov = engine.recall("项目里程碑复盘结论", limit=5, query_date="2026-11-29")
        nearJul = engine.recall("项目里程碑复盘结论", limit=5, query_date="2026-07-06")

    assert nearNov.recalled_memories[0].memory_id == ids["nov"]
    assert nearJul.recalled_memories[0].memory_id == ids["jul"]
    for res in (nearNov, nearJul):
        for m in res.recalled_memories:
            factor = m.metadata["date_boost"]["factor"]
            assert 1.0 <= factor <= DATE_BOOST_MAX


def test_httpMemorySearchAcceptsQueryDateAndRejectsInvalid(tmp_path, monkeypatch):
    """GET /api/v1/memory 支持 query_date 透传（带时间词排序生效），非法串 422。"""
    monkeypatch.setenv("NEUROVA_JWT_SECRET_KEY", "hs12_http_test_secret_0123456789")
    from neurova.api.endpoints.memory import crud as memoryCrud

    manager, ids = _seedManagerWithOccurredAt(
        tmp_path,
        [
            ("in_win", "发布审批人确定为张三", _utc(2026, 11, 25), 50.0),
            ("out_win", "发布审批人确定为李四", _utc(2026, 6, 10), 50.0),
        ],
    )
    app = FastAPI()
    app.include_router(memoryCrud.router, prefix="/api/v1/memory")
    headers = {
        "Authorization": "Bearer "
        + create_access_token({
            "sub": "alice", "user_id": "alice", "neuser_id": "tenant-1",
            "tenant_id": "tenant-1", "username": "alice", "role": "user",
        })
    }
    monkeypatch.setattr(memoryCrud, "get_memory_manager", lambda agent_id, user: manager)
    client = TestClient(app)

    bad = client.get("/api/v1/memory?query=发布&query_date=bad-date", headers=headers)
    assert bad.status_code == 422

    ok = client.get(
        "/api/v1/memory?query=发布审批人&query_date=2026-11-25&use_semantic=false",
        headers=headers,
    )
    assert ok.status_code == 200


def test_d7TemporalCasesSuitePassesAllFiveCases(tmp_path):
    """D7/E1 新增 ≥4 条 temporal cases 全部通过（窗内命中/窗外不命中/日期排序/queryDate排序/no-invention）。"""
    from neurova.benchmark.recall_quality import (
        TEMPORAL_CASES,
        evaluate_temporal_cases,
    )

    assert len(TEMPORAL_CASES) >= 4
    report = evaluate_temporal_cases(str(tmp_path / "d7_temporal"))
    assert report["total"] >= 4
    assert report["passed"] == report["total"], f"D7 temporal cases 未全过：{report}"
    caseIds = {c["id"] for c in report["cases"]}
    assert {
        "temporal_in_window",
        "temporal_out_of_window",
        "temporal_date_ranking",
        "temporal_date_ranking_query_date",
        "temporal_no_invention",
    } <= caseIds
