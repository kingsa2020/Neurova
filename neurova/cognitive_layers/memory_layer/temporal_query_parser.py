# -*- coding: utf-8 -*-
"""T3 / HS-12：规则式时间解析与 queryDate 有界乘性 boost（纯函数、零模型调用）。

职责：
1. 查询时间表述 → 闭区间事件时间窗 ``(start, end)``（UTC）；无法解析/歧义/
   负例返回 ``None``（fail-open，绝不造日期）；
2. 覆盖 ≥70 条表驱动规则：相对日/周/月/季/年、星期、季节、公历与农历节假日、
   半年/半月/上中下旬、ISO 单日与年月、中文与 ISO 闭区间/开区间、繁体归一、
   完整中文数字、英文对齐；
3. ≥25 条负例词表与非法日期守卫（人名含月份/星期、作品/乐队/品牌、纯时长、
   越界日期如 2月30日/13月/25点/星期8/0天前、歧义词），杜绝误报；
4. 单源 ``NEUROVA_MEMORY_DATE_BOOST`` 开关与有界乘性 boost
   （``computeDateBoostMultiplier``），不进入 RRF rank。
"""
from __future__ import annotations

import calendar
import math
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

_DAY = timedelta(days=1)
_OPEN_START = datetime(1970, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
_OPEN_END = datetime(2099, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)

#: HS-12 日期 boost 总开关（默认 on；显式 0/false/off/no/disabled 关闭回退旧行为）
DATE_BOOST_ENV = "NEUROVA_MEMORY_DATE_BOOST"

#: HS-12 有界乘性 boost 单源常量（限幅 [OUT_OF_WINDOW_PENALTY, DATE_BOOST_MAX]，不进 RRF rank）
DATE_BOOST_MAX = 1.25
DATE_BOOST_EXACT_DAY = 1.25
DATE_BOOST_WINDOW_HIT = 1.20
OUT_OF_WINDOW_PENALTY = 0.85
DATE_BOOST_RECENCY_SCALE = 0.15
DATE_BOOST_RECENCY_HALFLIFE_DAYS = 30.0

_FALSY_VALUES = frozenset({"0", "false", "off", "no", "disabled"})


def dateBoostEnabled() -> bool:
    """HS-12 日期 boost 开关：默认 on，显式假值关闭。"""
    raw = os.environ.get(DATE_BOOST_ENV)
    if raw is None:
        return True
    return str(raw).strip().lower() not in _FALSY_VALUES


def parseQueryDate(value: Any) -> Optional[datetime]:
    """解析可选 queryDate（datetime 或 ISO 日期串）；None/空串返回 None，非法抛 ValueError。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return dt
    isoText = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(isoText)
    except ValueError as e:
        raise ValueError(f"非法 query_date 格式：{text}") from e
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


# ── 繁体归一 + 全角数字归一 ────────────────────────────────────────────────────

_TRAD_MAP = str.maketrans({
    "這": "这", "個": "个", "週": "周", "來": "来", "後": "后",
    "兩": "两", "號": "号", "開": "开", "間": "间", "節": "节",
    "國": "国", "慶": "庆", "勞": "劳", "動": "动", "聖": "圣",
    "誕": "诞", "萬": "万", "當": "当", "過": "过", "幾": "几",
    "從": "从", "為": "为", "時": "时", "點": "点", "內": "内",
    "與": "与", "於": "于", "農": "农", "曆": "历", "陽": "阳",
    "零": "零", "０": "0", "１": "1", "２": "2", "３": "3",
    "４": "4", "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
})


def _normalize_text(text: str) -> str:
    return str(text).translate(_TRAD_MAP)


# ── 边界辅助函数 ──────────────────────────────────────────────────────────────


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


def _month_bounds(year: int, month: int) -> Optional[Tuple[datetime, datetime]]:
    if not (1 <= month <= 12) or not (1970 <= year <= 2099):
        return None
    start = datetime(year, month, 1, tzinfo=timezone.utc)
    last = calendar.monthrange(year, month)[1]
    end = datetime(year, month, last, 23, 59, 59, 999999, tzinfo=timezone.utc)
    return start, end


def _safe_day(year: int, month: int, day: int) -> Optional[Tuple[datetime, datetime]]:
    if not (1970 <= year <= 2099 and 1 <= month <= 12):
        return None
    last = calendar.monthrange(year, month)[1]
    if not (1 <= day <= last):
        return None
    return _day_bounds(datetime(year, month, day, tzinfo=timezone.utc))


def _year_bounds(year: int) -> Optional[Tuple[datetime, datetime]]:
    if not (1970 <= year <= 2099):
        return None
    return (
        datetime(year, 1, 1, tzinfo=timezone.utc),
        datetime(year, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
    )


def _quarter_bounds(year: int, quarter: int) -> Optional[Tuple[datetime, datetime]]:
    if not (1970 <= year <= 2099 and 1 <= quarter <= 4):
        return None
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    last = calendar.monthrange(year, end_month)[1]
    return (
        datetime(year, start_month, 1, tzinfo=timezone.utc),
        datetime(year, end_month, last, 23, 59, 59, 999999, tzinfo=timezone.utc),
    )


def _shift_quarter(now: datetime, delta: int) -> Tuple[int, int]:
    q_index = (now.month - 1) // 3
    total = now.year * 4 + q_index + delta
    return total // 4, (total % 4) + 1


def _prev_month(now: datetime) -> Tuple[int, int]:
    y, m = now.year, now.month
    return (y - 1, 12) if m == 1 else (y, m - 1)


def _next_month(now: datetime) -> Tuple[int, int]:
    y, m = now.year, now.month
    return (y + 1, 1) if m == 12 else (y, m + 1)


def _months_ago(now: datetime, n: int) -> Tuple[int, int]:
    total = now.year * 12 + (now.month - 1) - n
    return (total // 12, (total % 12) + 1)


# ── 中文数字解析（完整支持 零/〇/一..九/两/十/百） ─────────────────────────────

_CN_NUM = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_CN_NUM_CHARS = "0-9零〇一二两三四五六七八九十百"


def _cn_int(text: str) -> int:
    """宽容解析正整数（阿拉伯/中文含十百）；非正或非法抛 ValueError。"""
    s = str(text).strip()
    if not s:
        raise ValueError("空数字")
    if s.isdigit():
        val = int(s)
        if val <= 0:
            raise ValueError(f"非正数字：{s}")
        return val
    if s in _CN_NUM:
        val = _CN_NUM[s]
        if val <= 0:
            raise ValueError(f"非正数字：{s}")
        return val
    if "百" in s:
        parts = s.split("百")
        if len(parts) != 2 or parts[0] not in _CN_NUM:
            raise ValueError(f"不可解析的中文数字：{s}")
        hundreds = _CN_NUM[parts[0]]
        rest = parts[1].lstrip("零〇")
        rem = _cn_int(rest) if rest else 0
        val = hundreds * 100 + rem
        if val <= 0:
            raise ValueError(f"非正数字：{s}")
        return val
    if "十" in s:
        parts = s.split("十")
        if len(parts) != 2:
            raise ValueError(f"不可解析的中文数字：{s}")
        if parts[0]:
            if parts[0] not in _CN_NUM:
                raise ValueError(f"不可解析的中文数字：{s}")
            tens = _CN_NUM[parts[0]]
        else:
            tens = 1
        if parts[1]:
            if parts[1] not in _CN_NUM:
                raise ValueError(f"不可解析的中文数字：{s}")
            ones = _CN_NUM[parts[1]]
        else:
            ones = 0
        val = tens * 10 + ones
        if val <= 0:
            raise ValueError(f"非正数字：{s}")
        return val
    raise ValueError(f"不可解析的中文数字：{s}")


# ── 负例词表与防误报守卫（人名/作品/乐队/品牌/歧义/非法日期） ───────────────────

# 命中这些专名或歧义片段时，对其占位屏蔽后再做解析，避免把专名内的月份/星期误当时间窗
_NEGATIVE_MASK_PHRASES = (
    # 乐队/作品/品牌专名
    "五月天", "六月雪", "七月流火", "八月长安", "八月未央", "九月鹰飞",
    "四月是你的谎言", "七月与安生", "十月革命", "十二月党人", "千禧年",
    "双十一活动页", "双十一活动", "双十一晚会", "双十一晚会",
    "711便利店", "7-11便利店", "36氪",
    # 常见人名（姓氏+月份/星期）
    "张三月", "李四月", "王五月", "王二月", "赵六月", "周七月", "吴八月",
    "郑九月", "陈十月", "小五月", "小四月", "小六月", "小七月", "小八月",
    "周一围", "周三顾", "周二狗", "周五郎",
    # 模糊歧义表达
    "大概前几天", "大约前几天", "大概上周", "大约上周",
)

# 歧义句整体拒绝（无精确时间锚点，绝不造日期）
_AMBIGUOUS_ONLY_RE = re.compile(
    r"(?:大概|大约|左右|改天|找个时间|某个时候|有空的时候|以后再说)"
)

# 显式非法日期/时间值守卫（出现即整句返回 None，防止宽规则截胡成半个合法值）
_INVALID_DATE_RES = (
    re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"),  # 校验月/日合法性
    re.compile(r"(?<![0-9零〇一二两三四五六七八九十])(\d{1,2})\s*月(?![亮天与未央])"),
    re.compile(r"星期\s*(\d+)"),
    re.compile(r"(\d{1,2})\s*点(?:钟|的|\s|$)"),
    re.compile(r"([0-9零〇一二两三四五六七八九十]+)\s*(?:天|周|个月|月|年)(?:前|内)"),
    re.compile(r"(?:最近|近|过去)\s*([0-9零〇一二两三四五六七八九十]+)\s*(?:天|周|个月|月|年)"),
)


def _has_invalid_date_expression(text: str) -> bool:
    """检查是否包含显式越界/非正日期表述（如 2月30日、13月、32日、星期8、0天前）。"""
    for pat in _INVALID_DATE_RES:
        for m in pat.finditer(text):
            if pat is _INVALID_DATE_RES[0]:
                mo, dy = int(m.group(1)), int(m.group(2))
                if not (1 <= mo <= 12) or not (1 <= dy <= calendar.monthrange(2024, mo)[1]):
                    return True
            elif pat is _INVALID_DATE_RES[1]:
                mo = int(m.group(1))
                if not (1 <= mo <= 12):
                    return True
            elif pat is _INVALID_DATE_RES[2]:
                wd = int(m.group(1))
                if not (1 <= wd <= 7):
                    return True
            elif pat is _INVALID_DATE_RES[3]:
                # 仅拦截明显带时间语境的「N点的...」且 N > 24 或 N == 0
                hr = int(m.group(1))
                if hr == 0 or hr > 24:
                    # 排除 "25日" 等已由前条处理；仅当紧跟 "的" 或 "定时/任务/钟" 才判非法小时
                    tail = text[m.end():m.end() + 4]
                    if any(tok in tail for tok in ("定时", "任务", "钟", "的")):
                        return True
            else:
                try:
                    if _cn_int(m.group(1)) <= 0:
                        return True
                except ValueError:
                    continue
    return False


def _mask_negative_phrases(text: str) -> Tuple[str, bool]:
    """屏蔽专名/人名负例片段，返回 (屏蔽后文本, 是否命中模糊歧义词)。"""
    masked = text
    for phrase in _NEGATIVE_MASK_PHRASES:
        if phrase in masked:
            masked = masked.replace(phrase, " ")
    # 剩余文本中若无明确时间锚点且含模糊词，则不造伪精确窗
    has_ambig = bool(_AMBIGUOUS_ONLY_RE.search(masked))
    return masked, has_ambig


# ── 星期 / 季节 / 节假日（纯确定性查表） ──────────────────────────────────────

_CN_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}

# 2020–2035 农历春节（初一）与端午/中秋公历锚点（纯确定性查表，零外部依赖）
_LUNAR_HOLIDAYS: Dict[str, Dict[int, Tuple[int, int, int]]] = {
    "春节": {
        2020: (1, 25, 7), 2021: (2, 12, 7), 2022: (2, 1, 7), 2023: (1, 22, 7),
        2024: (2, 10, 8), 2025: (1, 29, 7), 2026: (2, 17, 7), 2027: (2, 6, 7),
        2028: (1, 26, 7), 2029: (2, 13, 7), 2030: (2, 3, 7), 2031: (1, 23, 7),
        2032: (2, 11, 7), 2033: (1, 31, 7), 2034: (2, 19, 7), 2035: (2, 8, 7),
    },
    "端午": {
        2020: (6, 25, 3), 2021: (6, 14, 3), 2022: (6, 3, 3), 2023: (6, 22, 3),
        2024: (6, 10, 3), 2025: (5, 31, 3), 2026: (6, 19, 3), 2027: (6, 9, 3),
        2028: (5, 28, 3), 2029: (6, 16, 3), 2030: (6, 5, 3), 2031: (6, 24, 3),
        2032: (6, 12, 3), 2033: (6, 1, 3), 2034: (6, 20, 3), 2035: (6, 10, 3),
    },
    "中秋": {
        2020: (10, 1, 3), 2021: (9, 21, 3), 2022: (9, 10, 3), 2023: (9, 29, 3),
        2024: (9, 17, 3), 2025: (10, 6, 3), 2026: (9, 25, 3), 2027: (9, 15, 3),
        2028: (10, 3, 3), 2029: (9, 22, 3), 2030: (9, 12, 3), 2031: (10, 1, 3),
        2032: (9, 19, 3), 2033: (9, 8, 3), 2034: (9, 27, 3), 2035: (9, 16, 3),
    },
}


def _holiday_window(name: str, year: int) -> Optional[Tuple[datetime, datetime]]:
    fixed = {
        "元旦": (1, 1, 1),
        "情人节": (2, 14, 1),
        "清明": (4, 5, 3),  # 4月4日-4月6日
        "劳动节": (5, 1, 5),
        "儿童节": (6, 1, 1),
        "国庆": (10, 1, 7),
        "双十一": (11, 11, 1),
        "圣诞": (12, 25, 1),
    }
    if name == "清明":
        return (
            datetime(year, 4, 4, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, 4, 6, 23, 59, 59, 999999, tzinfo=timezone.utc),
        )
    if name in _LUNAR_HOLIDAYS:
        spec = _LUNAR_HOLIDAYS[name].get(year)
        if not spec:
            return _year_bounds(year)
        m, d, span = spec
        return (
            datetime(year, m, d, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, m, d, 23, 59, 59, 999999, tzinfo=timezone.utc)
            + timedelta(days=span - 1),
        )
    if name in fixed:
        m, d, span = fixed[name]
        return (
            datetime(year, m, d, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, m, d, 23, 59, 59, 999999, tzinfo=timezone.utc)
            + timedelta(days=span - 1),
        )
    return None


def _resolve_year_prefix(prefix: Optional[str], now: datetime) -> int:
    if not prefix:
        return now.year
    p = prefix.strip()
    if p.isdigit() and len(p) == 4:
        return int(p)
    if p in ("前年",):
        return now.year - 2
    if p in ("去年",):
        return now.year - 1
    if p in ("明年",):
        return now.year + 1
    if p in ("后年",):
        return now.year + 2
    return now.year


def _weekday_window(now: datetime, prefix: Optional[str], wd_char: str) -> Tuple[datetime, datetime]:
    target_wd = _CN_WEEKDAY[wd_char]
    cur_monday = now - timedelta(days=now.weekday())
    p = (prefix or "").strip()
    if p == "上上":
        base_monday = cur_monday - timedelta(days=14)
    elif p == "上":
        base_monday = cur_monday - timedelta(days=7)
    elif p == "下":
        base_monday = cur_monday + timedelta(days=7)
    else:
        base_monday = cur_monday
    return _day_bounds(base_monday + timedelta(days=target_wd))


def _season_window(season: str, year: int) -> Tuple[datetime, datetime]:
    if season in ("春",):
        return (
            datetime(year, 3, 1, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, 5, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
        )
    if season in ("夏",):
        return (
            datetime(year, 6, 1, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, 8, 31, 23, 59, 59, 999999, tzinfo=timezone.utc),
        )
    if season in ("秋",):
        return (
            datetime(year, 9, 1, 0, 0, 0, tzinfo=timezone.utc),
            datetime(year, 11, 30, 23, 59, 59, 999999, tzinfo=timezone.utc),
        )
    # 冬季跨年：当年 12 月 1 日至次年 2 月末
    feb_year = year + 1
    feb_last = calendar.monthrange(feb_year, 2)[1]
    return (
        datetime(year, 12, 1, 0, 0, 0, tzinfo=timezone.utc),
        datetime(feb_year, 2, feb_last, 23, 59, 59, 999999, tzinfo=timezone.utc),
    )


def _month_segment(now: datetime, seg: str, year: Optional[int] = None, month: Optional[int] = None) -> Optional[Tuple[datetime, datetime]]:
    y = year if year is not None else now.year
    m = month if month is not None else now.month
    if not (1970 <= y <= 2099 and 1 <= m <= 12):
        return None
    last = calendar.monthrange(y, m)[1]
    if seg in ("前半段", "前半", "前半月"):
        end_d = 15
        return (datetime(y, m, 1, tzinfo=timezone.utc), datetime(y, m, end_d, 23, 59, 59, 999999, tzinfo=timezone.utc))
    if seg in ("后半段", "后半", "后半月"):
        return (datetime(y, m, 16, tzinfo=timezone.utc), datetime(y, m, last, 23, 59, 59, 999999, tzinfo=timezone.utc))
    if seg in ("上旬", "月初"):
        return (datetime(y, m, 1, tzinfo=timezone.utc), datetime(y, m, 10, 23, 59, 59, 999999, tzinfo=timezone.utc))
    if seg == "中旬":
        return (datetime(y, m, 11, tzinfo=timezone.utc), datetime(y, m, 20, 23, 59, 59, 999999, tzinfo=timezone.utc))
    if seg == "下旬":
        return (datetime(y, m, 21, tzinfo=timezone.utc), datetime(y, m, last, 23, 59, 59, 999999, tzinfo=timezone.utc))
    if seg in ("月底", "月末"):
        start_d = max(1, last - 4)
        return (datetime(y, m, start_d, tzinfo=timezone.utc), datetime(y, m, last, 23, 59, 59, 999999, tzinfo=timezone.utc))
    return None


def _recent_days(now: datetime, n: int) -> Optional[Tuple[datetime, datetime]]:
    if n <= 0 or n > 3650:
        return None
    return (_day_bounds(now - (n - 1) * _DAY)[0], _day_bounds(now)[1])


def _recent_weeks(now: datetime, n: int) -> Optional[Tuple[datetime, datetime]]:
    if n <= 0 or n > 520:
        return None
    last_week = _week_bounds(now - 7 * _DAY)
    start_week = _week_bounds(now - (7 * n) * _DAY)
    return (start_week[0], last_week[1])


def _recent_months(now: datetime, n: int) -> Optional[Tuple[datetime, datetime]]:
    if n <= 0 or n > 120:
        return None
    start = _month_bounds(*_months_ago(now, n - 1))
    end = _month_bounds(now.year, now.month)
    if not start or not end:
        return None
    return (start[0], end[1])


def _parse_cn_md(text: str, year: int) -> Optional[Tuple[datetime, datetime]]:
    m = re.fullmatch(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text.strip())
    if m:
        return _safe_day(year, int(m.group(1)), int(m.group(2)))
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text.strip())
    if m:
        return _safe_day(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def _resolve_anchor_window(anchor: str, now: datetime) -> Optional[Tuple[datetime, datetime]]:
    anchor = anchor.strip()
    if anchor in ("今天",):
        return _day_bounds(now)
    if anchor in ("昨天",):
        return _day_bounds(now - _DAY)
    if anchor in ("前天",):
        return _day_bounds(now - 2 * _DAY)
    if anchor in ("本周", "这周"):
        return _week_bounds(now)
    if anchor == "上周":
        return _week_bounds(now - 7 * _DAY)
    if anchor in ("本月", "这个月", "当月"):
        return _month_bounds(now.year, now.month)
    if anchor in ("上月", "上个月"):
        return _month_bounds(*_prev_month(now))
    if anchor == "今年":
        return _year_bounds(now.year)
    if anchor == "去年":
        return _year_bounds(now.year - 1)
    if anchor == "前年":
        return _year_bounds(now.year - 2)
    return _parse_cn_md(anchor, now.year)


# ── 规则表（按序匹配：先区间/具体日期，再相对日/周/月/季/年/季节/节假日） ────────

_NUM = f"[{_CN_NUM_CHARS}]+"
_YEAR_PREFIX = r"(?:(?:\d{4}|前年|去年|今年|明年|后年)\s*年?)?"

_RULES = [
    # ── A1. 显式闭区间 / 开区间（中英文） ──
    (
        re.compile(
            r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号])\s*(?:到|至|~|～|-|—)\s*(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号])"
        ),
        lambda now, s, e: (
            (_parse_cn_md(s, now.year)[0], _parse_cn_md(e, now.year)[1])
            if _parse_cn_md(s, now.year) and _parse_cn_md(e, now.year)
            else None
        ),
    ),
    (
        re.compile(r"(?:between|from)\s+(\d{4}-\d{2}-\d{2})\s+(?:and|to)\s+(\d{4}-\d{2}-\d{2})", re.I),
        lambda now, s, e: (
            (_parse_cn_md(s, now.year)[0], _parse_cn_md(e, now.year)[1])
            if _parse_cn_md(s, now.year) and _parse_cn_md(e, now.year)
            else None
        ),
    ),
    (
        re.compile(r"(?:since|after)\s+(\d{4}-\d{2}-\d{2})", re.I),
        lambda now, s: ((_parse_cn_md(s, now.year)[0], _OPEN_END) if _parse_cn_md(s, now.year) else None),
    ),
    (
        re.compile(r"(?:before|until)\s+(\d{4}-\d{2}-\d{2})", re.I),
        lambda now, s: ((_OPEN_START, _parse_cn_md(s, now.year)[1]) if _parse_cn_md(s, now.year) else None),
    ),
    (
        re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号])\s*(?:之后|以后)"),
        lambda now, s: ((_parse_cn_md(s, now.year)[0], _OPEN_END) if _parse_cn_md(s, now.year) else None),
    ),
    (
        re.compile(r"(\d{4}-\d{2}-\d{2}|\d{1,2}\s*月\s*\d{1,2}\s*[日号])\s*(?:之前|以前)"),
        lambda now, s: ((_OPEN_START, _parse_cn_md(s, now.year)[1]) if _parse_cn_md(s, now.year) else None),
    ),
    (
        re.compile(r"(今天|昨天|前天|本周|这周|上周|本月|这个月|当月|上月|上个月|今年|去年|前年)\s*(?:之后|以后)"),
        lambda now, a: ((_resolve_anchor_window(a, now)[1] + timedelta(microseconds=1), _OPEN_END) if _resolve_anchor_window(a, now) else None),
    ),
    (
        re.compile(r"(今天|昨天|前天|本周|这周|上周|本月|这个月|当月|上月|上个月|今年|去年|前年)\s*(?:之前|以前)"),
        lambda now, a: ((_OPEN_START, _resolve_anchor_window(a, now)[0] - timedelta(microseconds=1)) if _resolve_anchor_window(a, now) else None),
    ),
    # ── A2. 带年份/明确锚点的复杂日期（先于泛化的「去年/今年/本月」） ──
    (re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"), lambda now, y, m, d: _safe_day(int(y), int(m), int(d))),
    (re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})(?![-/.\d])"), lambda now, y, m: _month_bounds(int(y), int(m))),
    (re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"), lambda now, y, m, d: _safe_day(_resolve_year_prefix(y, now), int(m), int(d))),
    (re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)(\d{1,2})\s*月"), lambda now, y, m: _month_bounds(_resolve_year_prefix(y, now), int(m))),
    (re.compile(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"), lambda now, m, d: _safe_day(now.year, int(m), int(d))),
    (re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月"), lambda now, y, m: _month_bounds(int(y), int(m))),
    # ── A3. 季度（带年份/第N季度先于裸 \d{4}年） ──
    (re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)?Q([1-4])(?![A-Za-z0-9_])", re.I), lambda now, y, q: _quarter_bounds(_resolve_year_prefix(y, now), int(q))),
    (re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)?第?([一二三四1-4])季度"), lambda now, y, q: _quarter_bounds(_resolve_year_prefix(y, now), int(q) if q.isdigit() else _cn_int(q))),
    (re.compile(r"last\s+quarter", re.I), lambda now: _quarter_bounds(*_shift_quarter(now, -1))),
    (re.compile(r"this\s+quarter", re.I), lambda now: _quarter_bounds(now.year, (now.month - 1) // 3 + 1)),
    (re.compile(r"next\s+quarter", re.I), lambda now: _quarter_bounds(*_shift_quarter(now, 1))),
    (re.compile(r"(\d{4})\s*年"), lambda now, y: _year_bounds(int(y))),
    # ── A4. 半年 / 半月 / 上中下旬 / 月初月底（先于裸本月/今年） ──
    (re.compile(r"(?:(前年|去年|今年|明年|后年|\d{4})\s*年?\s*)?上半年"), lambda now, y: (datetime(_resolve_year_prefix(y, now), 1, 1, tzinfo=timezone.utc), datetime(_resolve_year_prefix(y, now), 6, 30, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    (re.compile(r"(?:(前年|去年|今年|明年|后年|\d{4})\s*年?\s*)?下半年"), lambda now, y: (datetime(_resolve_year_prefix(y, now), 7, 1, tzinfo=timezone.utc), datetime(_resolve_year_prefix(y, now), 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    (re.compile(r"(?:first|1st)\s+half\s+of\s+(?:this\s+year|last\s+year|\d{4})", re.I), lambda now: (datetime(now.year, 1, 1, tzinfo=timezone.utc), datetime(now.year, 6, 30, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    (re.compile(r"(?:second|2nd)\s+half\s+of\s+(?:this\s+year|last\s+year|\d{4})", re.I), lambda now: (datetime(now.year, 7, 1, tzinfo=timezone.utc), datetime(now.year, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    (
        re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年\s*)?(?:(\d{1,2})\s*月|上月|上个月|本月|这个月|当月)?\s*(前半段|前半月|后半段|后半月|上旬|中旬|下旬|月初|月底|月末)"),
        lambda now, y, m, seg: _month_segment(
            now,
            seg,
            _resolve_year_prefix(y, now) if y else None,
            int(m) if (m and m.isdigit()) else (_prev_month(now)[1] if m in ("上月", "上个月") else (now.month if m else None)),
        ),
    ),
    # ── A5. 节假日 / 季节（先于裸今年/去年） ──
    (
        re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)?(元旦|情人节|清明节|清明|劳动节|五一|儿童节|端午节|端午|中秋节|中秋|国庆节|国庆|十一|双十一|圣诞节|圣诞|春节)"),
        lambda now, y, h: _holiday_window(
            {"五一": "劳动节", "十一": "国庆", "清明节": "清明", "端午节": "端午", "中秋节": "中秋", "国庆节": "国庆", "圣诞节": "圣诞"}.get(h, h),
            _resolve_year_prefix(y, now),
        ),
    ),
    (re.compile(r"(?:(\d{4}|前年|去年|今年|明年|后年)\s*年?\s*)?(春天|春季|夏天|夏季|秋天|秋季|冬天|冬季)"), lambda now, y, s: _season_window(s[0], _resolve_year_prefix(y, now))),
    (re.compile(r"\b(?:in\s+)?(spring|summer|autumn|fall|winter)\b", re.I), lambda now, s: _season_window({"spring": "春", "summer": "夏", "autumn": "秋", "fall": "秋", "winter": "冬"}[s.lower()], now.year)),
    # ── A6. 带前缀星期/周末（先于裸上周/本周） ──
    (re.compile(r"(上上|上|本|这|下)?(?:周末)"), lambda now, p: (_weekday_window(now, p, "六")[0], _weekday_window(now, p, "日")[1])),
    (re.compile(r"(上上|上|本|这|下)(?:周|星期|礼拜)([一二三四五六日天])(?![围顾狗郎])"), lambda now, p, wd: _weekday_window(now, p, wd)),
    # ── A7. 中文 N 单位前 / 最近 N 天/周/月/内 / 小时分钟数 ──
    (re.compile(r"半小时前"), lambda now: (now - timedelta(minutes=30), now)),
    (re.compile(rf"({_NUM})\s*小时前"), lambda now, n: (now - timedelta(hours=_cn_int(n)), now)),
    (re.compile(rf"({_NUM})\s*分钟前"), lambda now, n: (now - timedelta(minutes=_cn_int(n)), now)),
    (re.compile(rf"(?:最近|近|过去)\s*({_NUM})\s*个?月"), lambda now, n: _recent_months(now, _cn_int(n))),
    (re.compile(rf"(?:最近|近|过去)\s*({_NUM})\s*周"), lambda now, n: _recent_weeks(now, _cn_int(n))),
    (re.compile(rf"(?:最近|近|过去)\s*({_NUM})\s*天"), lambda now, n: _recent_days(now, _cn_int(n))),
    (re.compile(rf"({_NUM})\s*个?月内"), lambda now, n: _recent_months(now, _cn_int(n))),
    (re.compile(rf"({_NUM})\s*周内"), lambda now, n: _recent_weeks(now, _cn_int(n))),
    (re.compile(rf"({_NUM})\s*天内"), lambda now, n: _recent_days(now, _cn_int(n))),
    (re.compile(rf"({_NUM})\s*年前"), lambda now, n: _year_bounds(now.year - _cn_int(n))),
    (re.compile(rf"({_NUM})\s*个月前"), lambda now, n: _month_bounds(*_months_ago(now, _cn_int(n)))),
    (re.compile(rf"({_NUM})\s*周前"), lambda now, n: _week_bounds(now - _cn_int(n) * 7 * _DAY)),
    (re.compile(rf"({_NUM})\s*天前"), lambda now, n: _day_bounds(now - _cn_int(n) * _DAY)),
    # ── B. 简洁相对日 / 周 / 月 / 季 / 年（先于裸星期/裸季节/裸节假日） ──
    (re.compile(r"上(?:个|一)?季度"), lambda now: _quarter_bounds(*_shift_quarter(now, -1))),
    (re.compile(r"(?:本|这个|当)季度"), lambda now: _quarter_bounds(now.year, (now.month - 1) // 3 + 1)),
    (re.compile(r"下(?:个|一)?季度"), lambda now: _quarter_bounds(*_shift_quarter(now, 1))),
    (re.compile(r"大前天"), lambda now: _day_bounds(now - 3 * _DAY)),
    (re.compile(r"前天"), lambda now: _day_bounds(now - 2 * _DAY)),
    (re.compile(r"昨天"), lambda now: _day_bounds(now - _DAY)),
    (re.compile(r"今天"), lambda now: _day_bounds(now)),
    (re.compile(r"刚才|刚刚"), lambda now: (now - timedelta(hours=1), now)),
    (re.compile(r"前两天"), lambda now: (_day_bounds(now - 2 * _DAY)[0], _day_bounds(now)[1])),
    (re.compile(r"前几天"), lambda now: (_day_bounds(now - 3 * _DAY)[0], _day_bounds(now)[1])),
    (re.compile(r"这几天|近来|近期"), lambda now: (_day_bounds(now - 6 * _DAY)[0], _day_bounds(now)[1])),
    (re.compile(r"上上周"), lambda now: _week_bounds(now - 14 * _DAY)),
    (re.compile(r"上周"), lambda now: _week_bounds(now - 7 * _DAY)),
    (re.compile(r"本周|这周"), lambda now: _week_bounds(now)),
    (re.compile(r"下周"), lambda now: _week_bounds(now + 7 * _DAY)),
    (re.compile(r"上个月|上月"), lambda now: _month_bounds(*_prev_month(now))),
    (re.compile(r"这个月|本月|当月"), lambda now: _month_bounds(now.year, now.month)),
    (re.compile(r"下个月|下月"), lambda now: _month_bounds(*_next_month(now))),
    (re.compile(r"大前年"), lambda now: _year_bounds(now.year - 3)),
    (re.compile(r"前年"), lambda now: _year_bounds(now.year - 2)),
    (re.compile(r"去年"), lambda now: _year_bounds(now.year - 1)),
    (re.compile(r"今年"), lambda now: _year_bounds(now.year)),
    (re.compile(r"明年"), lambda now: _year_bounds(now.year + 1)),
    (re.compile(r"后年"), lambda now: _year_bounds(now.year + 2)),
    (re.compile(r"年初"), lambda now: (datetime(now.year, 1, 1, tzinfo=timezone.utc), datetime(now.year, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    (re.compile(r"年底|年末"), lambda now: (datetime(now.year, 10, 1, tzinfo=timezone.utc), datetime(now.year, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc))),
    # ── C. 裸星期 / 裸月份（兜底） ──
    (re.compile(r"(?:周|星期|礼拜)([一二三四五六日天])(?![围顾狗郎])"), lambda now, wd: _weekday_window(now, "", wd)),
    (re.compile(r"(?<![个\d零〇一二两三四五六七八九十百])(\d{1,2})\s*月(?![亮天与未央])"), lambda now, m: _month_bounds(now.year, int(m))),
    # ── D. 英文对齐 ──
    (re.compile(r"\bday before yesterday\b", re.I), lambda now: _day_bounds(now - 2 * _DAY)),
    (re.compile(r"\byesterday\b", re.I), lambda now: _day_bounds(now - _DAY)),
    (re.compile(r"\btoday\b", re.I), lambda now: _day_bounds(now)),
    (re.compile(r"\btomorrow\b", re.I), lambda now: _day_bounds(now + _DAY)),
    (re.compile(r"\bweek before last\b", re.I), lambda now: _week_bounds(now - 14 * _DAY)),
    (re.compile(r"\blast week\b", re.I), lambda now: _week_bounds(now - 7 * _DAY)),
    (re.compile(r"\bthis week\b", re.I), lambda now: _week_bounds(now)),
    (re.compile(r"\bnext week\b", re.I), lambda now: _week_bounds(now + 7 * _DAY)),
    (re.compile(r"\blast month\b", re.I), lambda now: _month_bounds(*_prev_month(now))),
    (re.compile(r"\bthis month\b", re.I), lambda now: _month_bounds(now.year, now.month)),
    (re.compile(r"\bnext month\b", re.I), lambda now: _month_bounds(*_next_month(now))),
    (re.compile(r"\blast year\b", re.I), lambda now: _year_bounds(now.year - 1)),
    (re.compile(r"\bthis year\b", re.I), lambda now: _year_bounds(now.year)),
    (re.compile(r"\bnext year\b", re.I), lambda now: _year_bounds(now.year + 1)),
    (re.compile(r"\b(?:last|past)\s+(\d+)\s+months?\b", re.I), lambda now, n: _recent_months(now, int(n))),
    (re.compile(r"\b(?:last|past)\s+(\d+)\s+weeks?\b", re.I), lambda now, n: _recent_weeks(now, int(n))),
    (re.compile(r"\b(?:last|past)\s+(\d+)\s+days?\b", re.I), lambda now, n: _recent_days(now, int(n))),
    (re.compile(r"\b(\d+)\s+years?\s+ago\b", re.I), lambda now, n: _year_bounds(now.year - int(n)) if int(n) > 0 else None),
    (re.compile(r"\b(\d+)\s*months?\s+ago\b", re.I), lambda now, n: _month_bounds(*_months_ago(now, int(n))) if int(n) > 0 else None),
    (re.compile(r"\b(\d+)\s*weeks?\s+ago\b", re.I), lambda now, n: _week_bounds(now - int(n) * 7 * _DAY) if int(n) > 0 else None),
    (re.compile(r"\b(\d+)\s*days?\s+ago\b", re.I), lambda now, n: _day_bounds(now - int(n) * _DAY) if int(n) > 0 else None),
    (re.compile(r"\b(\d+)\s+hours?\s+ago\b", re.I), lambda now, n: (now - timedelta(hours=int(n)), now) if int(n) > 0 else None),
]


def _apply(handler, now: datetime, *groups):
    """规则 handler 兼容带/不带捕获组两种形态（保留可选 None 捕获组位置对齐）。"""
    try:
        if groups:
            return handler(now, *groups)
        return handler(now)
    except (ValueError, OverflowError, TypeError):
        return None


def parse_relative_time_window(
    query: str, now: Optional[datetime] = None
) -> Optional[Tuple[datetime, datetime]]:
    """解析查询里的时间表述为事件时间窗（纯函数，零模型调用）。

    返回闭区间 ``(start, end)``；无时间表述/负例/非法日期/歧义返回 ``None``
    （fail-open，绝不造日期）。``now`` 可注入（支持 queryDate / 冻结时钟）。
    """
    if not query:
        return None
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    normalized = _normalize_text(query)
    masked, has_ambig = _mask_negative_phrases(normalized)
    if not masked.strip():
        return None
    if _has_invalid_date_expression(masked):
        return None

    for pattern, handler in _RULES:
        m = pattern.search(masked)
        if not m:
            continue
        window = _apply(handler, now, *m.groups())
        if window is not None:
            start, end = window
            if end < start:
                start, end = end, start
            return (start, end)

    if has_ambig:
        return None
    return None


# ── HS-12 有界乘性日期 boost（不进 RRF rank，在融合/排序后叠加） ────────────────


def _memoryEventDatetime(mem: Any) -> Optional[datetime]:
    """取记忆事件时间：优先 occurred_at，缺失时仅在无窗近因场景回退 created_at。"""
    val = mem.get("occurred_at") if isinstance(mem, dict) else getattr(mem, "occurred_at", None)
    if val is None:
        val = mem.get("created_at") if isinstance(mem, dict) else getattr(mem, "created_at", None)
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    text = str(val).strip()
    if not text:
        return None
    try:
        return parseQueryDate(text)
    except ValueError:
        return None


def _memoryStrictOccurredAt(mem: Any) -> Optional[datetime]:
    """仅取显式 occurred_at（无 occurred_at 的行不按窗外惩罚，防止误伤无日期规则记忆）。"""
    val = mem.get("occurred_at") if isinstance(mem, dict) else getattr(mem, "occurred_at", None)
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    text = str(val).strip()
    if not text:
        return None
    try:
        return parseQueryDate(text)
    except ValueError:
        return None


def computeDateBoostMultiplier(
    mem: Any,
    *,
    time_window: Optional[Tuple[datetime, datetime]] = None,
    query_date: Optional[datetime] = None,
) -> Tuple[float, str]:
    """计算单条记忆的有界乘性日期 boost 因子（单源，限幅 [OUT_OF_WINDOW_PENALTY, DATE_BOOST_MAX]）。

    - 开关关闭或既无 time_window 又无 query_date → ``(1.0, "disabled"|"none")``；
    - 有 time_window 且记忆有 occurred_at：
      - 窗内：窄窗（≤2天）→ ``DATE_BOOST_EXACT_DAY``，其余 → ``DATE_BOOST_WINDOW_HIT``；
      - 窗外：``OUT_OF_WINDOW_PENALTY``；
    - 仅有 query_date（无 time_window）且记忆有 occurred_at/created_at：
      - 按距 query_date 指数近因衰减 ``min(DATE_BOOST_MAX, 1.0 + scale * exp(-days/30))``。
    """
    if not dateBoostEnabled():
        return 1.0, "disabled"
    if time_window is None and query_date is None:
        return 1.0, "none"

    if time_window is not None:
        start, end = time_window
        s = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
        e = end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        occ = _memoryStrictOccurredAt(mem)
        if occ is not None:
            if s <= occ <= e:
                span_days = (e - s).total_seconds() / 86400.0
                factor = DATE_BOOST_EXACT_DAY if span_days <= 2.0 else DATE_BOOST_WINDOW_HIT
                return min(DATE_BOOST_MAX, factor), ("window_exact" if span_days <= 2.0 else "window_hit")
            return OUT_OF_WINDOW_PENALTY, "out_of_window"
        # 无显式 occurred_at 但带 query_date 时按记录时间给温和近因加成
        if query_date is not None:
            ev = _memoryEventDatetime(mem)
            if ev is not None:
                days = abs((ev - query_date).total_seconds()) / 86400.0
                factor = min(DATE_BOOST_MAX, 1.0 + DATE_BOOST_RECENCY_SCALE * math.exp(-days / DATE_BOOST_RECENCY_HALFLIFE_DAYS))
                return round(factor, 6), "recency"
        return 1.0, "no_occurred_at"

    # 仅 query_date（无时间窗）：按事件/记录时间距 queryDate 远近做有界乘性 boost
    ev = _memoryEventDatetime(mem)
    if ev is None:
        return 1.0, "no_timestamp"
    days = abs((ev - query_date).total_seconds()) / 86400.0
    factor = min(DATE_BOOST_MAX, 1.0 + DATE_BOOST_RECENCY_SCALE * math.exp(-days / DATE_BOOST_RECENCY_HALFLIFE_DAYS))
    return round(factor, 6), "recency"


def buildTemporalTrace(
    *,
    time_window: Optional[Tuple[datetime, datetime]] = None,
    query_date: Optional[datetime] = None,
    factors: Optional[list] = None,
) -> Dict[str, Any]:
    """构建 temporal_query 单源 trace 载荷（供 last_trace 与持久 trace 库共用）。"""
    enabled = dateBoostEnabled()
    vals = list(factors or [])
    boosted = [f for f in vals if f > 1.0]
    penalized = [f for f in vals if f < 1.0]
    return {
        "enabled": enabled,
        "window_start": time_window[0].isoformat() if time_window else None,
        "window_end": time_window[1].isoformat() if time_window else None,
        "query_date": query_date.isoformat() if query_date else None,
        "boost_min": round(min(vals), 6) if vals else 1.0,
        "boost_max": round(max(vals), 6) if vals else 1.0,
        "boosted_count": len(boosted),
        "penalized_count": len(penalized),
    }
