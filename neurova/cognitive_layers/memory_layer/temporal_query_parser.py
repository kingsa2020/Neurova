# -*- coding: utf-8 -*-
"""T3：规则式相对日期解析——查询时间表述→事件时间窗（超越计划批次二）。

纯函数、零模型调用（与 judgeClauseConflict 同哲学：判定链确定性优先）。
输出闭区间 [start, end]（整天粒度，end 含当日 23:59:59.999999）；
无法解析返回 None——recall() 接线处 fail-open 退化不带窗（T2 语义）。

边界口径：
- 「周」按自然周（周一为首日）；「本周」含今天，「上周」=上一个自然周。
- 「N 天前」=NOW-N 天的单日；「最近 N 天」=[NOW-(N-1) 天, 今天]。
- 「N 周前」=NOW-N 周所在的自然周。
- 「X 月 X 日」缺省当年；「X 月」当年该月；「YYYY 年」整年；「YYYY 年 M 月」整月。
- 英文对齐中文口径（today/yesterday/last week/this month/last year/N days ago）。

消费方：NeurovaRecallEngine.recall() 的 time_window 自动接线（唯一咽喉）。
"""
from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

_DAY = timedelta(days=1)


def _day_bounds(day: datetime) -> Tuple[datetime, datetime]:
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + _DAY - timedelta(microseconds=1)
    return start, end


def _week_bounds(any_day: datetime) -> Tuple[datetime, datetime]:
    """自然周边界（周一为首日）。"""
    monday = any_day - timedelta(days=any_day.weekday())
    start = monday.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=7) - timedelta(microseconds=1)
    return start, end


def _month_bounds(year: int, month: int) -> Tuple[datetime, datetime]:
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    last = calendar.monthrange(year, month)[1]
    end = datetime(year, month, last, 23, 59, 59, 999999, tzinfo=timezone.utc)
    return start, end


def _year_bounds(year: int) -> Tuple[datetime, datetime]:
    return (
        datetime(year, 1, 1, tzinfo=timezone.utc),
        datetime(year, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
    )


# 中文数字映射（「两周前」「三个月前」是高频表述）
_CN_NUM = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _cn_int(text: str) -> int:
    """中文/阿拉伯数字宽容转换：「两」→2、「3」→3；不可解析抛 ValueError。"""
    text = text.strip()
    if text.isdigit():
        return int(text)
    if text in _CN_NUM:
        return _CN_NUM[text]
    # 「十几」「二十三」简单组合（十=10 位权，覆盖 11-99 常用段）
    if "十" in text:
        parts = text.split("十")
        tens = _CN_NUM.get(parts[0], 1) if parts[0] else 1
        ones = _CN_NUM.get(parts[1], 0) if len(parts) > 1 and parts[1] else 0
        return tens * 10 + ones
    raise ValueError(f"不可解析的中文数字：{text}")


# 规则表：模式（按序匹配，先具体后泛化）→ 窗构造。全部确定性，零模型调用。
_RULES = [
    # ── 中文相对日 ──
    (re.compile(r"大前天"), lambda now: _day_bounds(now - 3 * _DAY)),
    (re.compile(r"前天"), lambda now: _day_bounds(now - 2 * _DAY)),
    (re.compile(r"昨天"), lambda now: _day_bounds(now - _DAY)),
    (re.compile(r"今天"), lambda now: _day_bounds(now)),
    # ── 中文相对周/月/年 ──
    (re.compile(r"上上周"), lambda now: _week_bounds(now - 14 * _DAY)),
    (re.compile(r"上周"), lambda now: _week_bounds(now - 7 * _DAY)),
    (re.compile(r"本周"), lambda now: _week_bounds(now)),
    (re.compile(r"这周"), lambda now: _week_bounds(now)),
    (re.compile(r"上个月|上月"), lambda now: _month_bounds(*_prev_month(now))),
    (re.compile(r"这个月|本月"), lambda now: _month_bounds(now.year, now.month)),
    (re.compile(r"前年"), lambda now: _year_bounds(now.year - 2)),
    (re.compile(r"去年"), lambda now: _year_bounds(now.year - 1)),
    (re.compile(r"今年"), lambda now: _year_bounds(now.year)),
    # ── 中文 N 单位前 / 最近 N 天（捕获组走 _cn_int 宽容转换）──
    (re.compile(r"最近\s*([0-9一二两三四五六七八九十]+)\s*天"), lambda now, n: (_day_bounds(now - (_cn_int(n) - 1) * _DAY)[0], _day_bounds(now)[1])),
    (re.compile(r"([0-9一二两三四五六七八九十]+)\s*个月前"), lambda now, n: _month_bounds(*_months_ago(now, _cn_int(n)))),
    (re.compile(r"([0-9一二两三四五六七八九十]+)\s*周前"), lambda now, n: _week_bounds(now - _cn_int(n) * 7 * _DAY)),
    (re.compile(r"([0-9一二两三四五六七八九十]+)\s*天前"), lambda now, n: _day_bounds(now - _cn_int(n) * _DAY)),
    # ── 中文绝对日期（缺省当年）──
    (re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月"), lambda now, y, m: _month_bounds(int(y), int(m))),
    (re.compile(r"(\d{4})\s*年"), lambda now, y: _year_bounds(int(y))),
    (re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"), lambda now, m, d: _day_bounds(datetime(now.year, int(m), int(d), tzinfo=timezone.utc))),
    (re.compile(r"(\d{1,2})\s*月"), lambda now, m: _month_bounds(now.year, int(m))),
    # ── 英文 ──
    (re.compile(r"day before yesterday", re.I), lambda now: _day_bounds(now - 2 * _DAY)),
    (re.compile(r"yesterday", re.I), lambda now: _day_bounds(now - _DAY)),
    (re.compile(r"today", re.I), lambda now: _day_bounds(now)),
    (re.compile(r"week before last", re.I), lambda now: _week_bounds(now - 14 * _DAY)),
    (re.compile(r"last week", re.I), lambda now: _week_bounds(now - 7 * _DAY)),
    (re.compile(r"this week", re.I), lambda now: _week_bounds(now)),
    (re.compile(r"last month", re.I), lambda now: _month_bounds(*_prev_month(now))),
    (re.compile(r"this month", re.I), lambda now: _month_bounds(now.year, now.month)),
    (re.compile(r"last year", re.I), lambda now: _year_bounds(now.year - 1)),
    (re.compile(r"this year", re.I), lambda now: _year_bounds(now.year)),
    (re.compile(r"last (\d+) days?", re.I), lambda now, n: (_day_bounds(now - (int(n) - 1) * _DAY)[0], _day_bounds(now)[1])),
    (re.compile(r"(\d+)\s*months? ago", re.I), lambda now, n: _month_bounds(*_months_ago(now, int(n)))),
    (re.compile(r"(\d+)\s*weeks? ago", re.I), lambda now, n: _week_bounds(now - int(n) * 7 * _DAY)),
    (re.compile(r"(\d+)\s*days? ago", re.I), lambda now, n: _day_bounds(now - int(n) * _DAY)),
]


def _prev_month(now: datetime) -> Tuple[int, int]:
    y, m = now.year, now.month
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _months_ago(now: datetime, n: int) -> Tuple[int, int]:
    total = now.year * 12 + (now.month - 1) - n
    return (total // 12, (total % 12) + 1)


def _apply(handler, now: datetime, *groups):
    """规则 handler 兼容带/不带捕获组两种形态。"""
    if groups:
        try:
            return handler(now, *groups)
        except (ValueError, OverflowError):
            return None
    return handler(now)


def parse_relative_time_window(
    query: str, now: Optional[datetime] = None
) -> Optional[Tuple[datetime, datetime]]:
    """解析查询里的时间表述为事件时间窗。

    返回闭区间 (start, end)；无时间表述/不可解析返回 None（调用方 fail-open
    退化不带窗）。now 可注入（评测冻结时钟）；缺省真实时钟。**零模型调用**。
    """
    if not query:
        return None
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    for pattern, handler in _RULES:
        m = pattern.search(query)
        if not m:
            continue
        groups = [g for g in m.groups() if g is not None]
        window = _apply(handler, now, *groups)
        if window is not None:
            start, end = window
            if end < start:
                start, end = end, start
            return (start, end)
    return None
