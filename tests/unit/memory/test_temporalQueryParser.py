# -*- coding: utf-8 -*-
"""T3：规则式相对日期解析——查询时间表述→事件时间窗（超越计划批次二）。

问题：T2 temporal 通道吃显式 (start, end) 窗，但查询里的「上周/昨天/
去年 3 月」没有解析层——时间窗喂不进去。T3 落表驱动规则解析器（纯函数、
零模型调用——与 judgeClauseConflict 同哲学：确定性优先），接线点在
recall() 单一咽喉（time_window 参数缺省时自动解析，失败退化不带窗）。

验收：≥20 表达式表驱动先红后绿；fail-open（无时间词→None）。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
    parse_relative_time_window,
)

pytestmark = pytest.mark.timeout(120)

NOW = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)  # 周一


def _d(y, m, dd, hh=0, mi=0, ss=0, us=0):
    return datetime(y, m, dd, hh, mi, ss, us, tzinfo=timezone.utc)


# 表驱动：query → 期望 (start, end)（闭窗近似，允许端点 ±1 天内误差由
# 断言显式写死；None=应解析失败退化）
CASES = [
    # ── 中文相对日 ──
    ("今天的日报", _d(2026, 11, 30, 0, 0), _d(2026, 11, 30, 23, 59, 59, 999999)),
    ("昨天说了什么", _d(2026, 11, 29, 0, 0), _d(2026, 11, 29, 23, 59, 59, 999999)),
    ("前天的会议记录", _d(2026, 11, 28, 0, 0), _d(2026, 11, 28, 23, 59, 59, 999999)),
    # ── 中文相对周/月/年 ──
    ("上周的部署评审", _d(2026, 11, 23, 0, 0), _d(2026, 11, 29, 23, 59, 59, 999999)),
    ("本月的关键决定", _d(2026, 11, 1, 0, 0), _d(2026, 11, 30, 23, 59, 59, 999999)),
    ("上月的 OKR 复盘", _d(2026, 10, 1, 0, 0), _d(2026, 10, 31, 23, 59, 59, 999999)),
    ("今年的立项记录", _d(2026, 1, 1, 0, 0), _d(2026, 12, 31, 23, 59, 59, 999999)),
    ("去年的年会", _d(2025, 1, 1, 0, 0), _d(2025, 12, 31, 23, 59, 59, 999999)),
    ("本周的任务清单", _d(2026, 11, 30, 0, 0), _d(2026, 12, 6, 23, 59, 59, 999999)),
    # ── 中文 N 单位前 ──
    ("3 天前的问题", _d(2026, 11, 27, 0, 0), _d(2026, 11, 27, 23, 59, 59, 999999)),
    ("两周前的话", _d(2026, 11, 16, 0, 0), _d(2026, 11, 22, 23, 59, 59, 999999)),
    ("最近 7 天的安排", _d(2026, 11, 24, 0, 0), _d(2026, 11, 30, 23, 59, 59, 999999)),
    # ── 中文绝对日期 ──
    ("11 月 20 日的评审", _d(2026, 11, 20, 0, 0), _d(2026, 11, 20, 23, 59, 59, 999999)),
    ("2025 年 3 月的事", _d(2025, 3, 1, 0, 0), _d(2025, 3, 31, 23, 59, 59, 999999)),
    # ── 英文 ──
    ("what did I say yesterday", _d(2026, 11, 29, 0, 0), _d(2026, 11, 29, 23, 59, 59, 999999)),
    ("last week's decisions", _d(2026, 11, 23, 0, 0), _d(2026, 11, 29, 23, 59, 59, 999999)),
    ("this month's plan", _d(2026, 11, 1, 0, 0), _d(2026, 11, 30, 23, 59, 59, 999999)),
    ("last year notes", _d(2025, 1, 1, 0, 0), _d(2025, 12, 31, 23, 59, 59, 999999)),
    ("3 days ago", _d(2026, 11, 27, 0, 0), _d(2026, 11, 27, 23, 59, 59, 999999)),
    ("2 weeks ago", _d(2026, 11, 16, 0, 0), _d(2026, 11, 22, 23, 59, 59, 999999)),
]


@pytest.mark.parametrize("query,expected_start,expected_end", CASES)
def test_parseTableDriven(query, expected_start, expected_end):
    result = parse_relative_time_window(query, now=NOW)
    assert result is not None, f"「{query}」应解析出时间窗"
    start, end = result
    assert start == expected_start, f"「{query}」窗起点：{start} != {expected_start}"
    assert end == expected_end, f"「{query}」窗终点：{end} != {expected_end}"


@pytest.mark.parametrize(
    "query",
    ["部署评审", "报销的审批流程是什么", "帮我算算居住成本", ""],
)
def test_noTimeExpressionReturnsNone(query):
    """fail-open：无时间表述→None（退化不带窗，recall 行为不变）。"""
    assert parse_relative_time_window(query, now=NOW) is None


def test_recallFlatParsesRelativeWindowAndEnablesTemporal(monkeypatch):
    from neurova.cognitive_layers.memory_layer.neurova_recall import NeurovaRecallEngine, RecallChannel

    engine = NeurovaRecallEngine(memory_manager=None, use_plugins=False)
    seen = {}

    def capture(query, channels, limit, **kwargs):
        seen["channels"] = channels
        seen["time_window"] = kwargs.get("time_window")
        return []

    monkeypatch.setattr(engine, "_phase1_multichannel_recall", capture)
    assert engine.recall_flat("昨天的部署评审", limit=5) == []
    assert RecallChannel.TEMPORAL in seen["channels"]
    assert seen["time_window"] == (_d(2026, 11, 29, 0, 0), _d(2026, 11, 29, 23, 59, 59, 999999))
