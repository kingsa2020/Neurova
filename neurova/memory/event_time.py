# -*- coding: utf-8 -*-
"""HS-10 写入抽取质量六维校验与事件时间抽取单源（2026-12-20）。

职责边界（R6 单一事实源）：
1. 事件时间抽取与归一化：
   - 蒸馏 LLM 输出结构化 ``eventTime{occurredAt?, start?, end?, confidence}``（兼兼容旧
     ``event_time`` 字符串）；
   - 主写路径 ``MemoryManager.remember`` 与 HTTP ``POST /api/v1/memory`` 确定性抽取
     （零 LLM；复用 ``temporal_query_parser.parse_relative_time_window`` 相对日期单源，
     不另造第二份规则表）；
   - 高置信门控（``EVENT_TIME_HIGH_CONFIDENCE = 0.7``）：仅高置信且非模糊/非臆造日期
     写入 ``occurred_at``；低置信、模糊表述、无日期或非法日期一律保留 ``mentioned_at``，
     ``eventTimeConfidence`` 如实记入 metadata，绝不覆盖既有 ``mentioned_at``；
   - 回退开关 ``NEUROVA_MEMORY_EVENT_TIME_EXTRACT``（默认 on；显式 0/off/false/no 关闭）。
2. 写入质量六维校验（蒸馏输出）：
   - ``WRITE_QUALITY_DIMENSIONS = ("necessity", "selectivity", "attribution",
     "no_invention", "language", "confidence")``；
   - 不满足硬底线（寒暄/无信息元话语/原语言漂移/极低置信 <0.4）→ 丢弃（``drop``）；
   - 软缺陷（中置信 0.4~0.7 / 说话人归属错位 / 臆造日期剥离）→ 显式降级待审
     （``pending_review``，写 ``needsReview=True`` 与 ``qualityIssues``），绝不静默通过。
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

#: 主写事件时间抽取开关（默认 on；显式 0/off/false/no/disabled 关闭）
EVENT_TIME_EXTRACT_ENV = "NEUROVA_MEMORY_EVENT_TIME_EXTRACT"

#: 事件时间高置信单源阈值：仅 >= 该值才写入 occurred_at
EVENT_TIME_HIGH_CONFIDENCE = 0.7

#: 蒸馏候选质量置信度门：低于 DROP 丢弃；[DROP, REVIEW) 降级为 pending_review
DISTILL_DROP_CONFIDENCE = 0.4
DISTILL_REVIEW_CONFIDENCE = 0.7

#: 写入质量六维（单源常量；prompt、校验器、EvalCase 与测试共用）
WRITE_QUALITY_DIMENSIONS: Tuple[str, ...] = (
    "necessity",
    "selectivity",
    "attribution",
    "no_invention",
    "language",
    "confidence",
)

#: 蒸馏输出单源字段清单（与 prompt schema 及解析器对齐）
DISTILL_OUTPUT_FIELDS: Tuple[str, ...] = (
    "content",
    "category",
    "memory_type",
    "subtype",
    "speaker",
    "confidence",
    "eventTime",
    "entities",
)

#: 结构化事件时间单源字段清单
EVENT_TIME_FIELDS: Tuple[str, ...] = (
    "occurredAt",
    "start",
    "end",
    "confidence",
)

#: 说话人归属合法闭集
VALID_SPEAKER_ATTRIBUTIONS: Tuple[str, ...] = (
    "user",
    "assistant",
    "third_party",
    "unknown",
)

#: 必然性底线：去标点后有效字符数下限
MIN_NECESSITY_CHARS = 4

#: 合理年份区间（防把无关数字串或非法时间戳当事件日期）
_MIN_VALID_YEAR = 1900
_MAX_VALID_YEAR = 2100

#: 模糊/不确信时间词：命中即降为低置信，绝不写入 occurred_at
_VAGUE_TIME_RE = re.compile(
    r"(?:最近|近来|前几天|前一阵|改天|改日|有空|大概|大约|左右|前后|以后|将来|迟早|"
    r"待定|还没定|尚未确定|不确定|近期|这段时间|那一阵|某天|"
    r"\brecently\b|\blately\b|\bsoon\b|\bsomeday\b|\bsometime\b|\baround\b|"
    r"\bapprox(?:imately)?\b|\beventually\b|\bmaybe\b|\buncertain\b)",
    re.IGNORECASE,
)

#: 源文本时间线索检测（防臆造门：用于判断源对话是否真的提及过时间）
_TEMPORAL_CUE_RE = re.compile(
    r"(?:(?:19|20|21)\d{2}\s*[-/年.])|"
    r"(?:\d{1,2}\s*月\s*\d{1,2}\s*[日号]?)|"
    r"(?:大前天|前天|昨天|今天|今日|昨日|前日|明天|后天|"
    r"上上周|上周|本周|这周|下周|上个月|上月|这个月|本月|下个月|下月|"
    r"前年|去年|今年|明年|周[一二三四五六日天]|星期[一二三四五六日天]|礼拜[一二三四五六日天]|"
    r"[0-9一二两三四五六七八九十]+\s*(?:天前|周前|个月前|年前))|"
    r"(?:\bday\s+before\s+yesterday\b|\byesterday\b|\btoday\b|\btomorrow\b|"
    r"\blast\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
    r"\bthis\s+(?:week|month|year)\b|\bnext\s+(?:week|month|year|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
    r"\b\d+\s+(?:days?|weeks?|months?|years?)\s+ago\b)",
    re.IGNORECASE,
)

#: 精确绝对日期：ISO 日期/时间（前后不得紧贴字母或版本号点号，如 v2026.11.20）
_ISO_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9.])"
    r"(\d{4})-(\d{1,2})-(\d{1,2})"
    r"(?:[T\s](\d{1,2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:?\d{2})?)?"
    r"(?![A-Za-z0-9.])"
)

#: 精确中文年月日（可选时分）
_CN_ABS_DATE_RE = re.compile(
    r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]"
    r"(?:\s*(\d{1,2})\s*[:：]\s*(\d{2})(?::(\d{2}))?)?"
)

#: 精确斜杠日期 YYYY/M/D（可选时分）
_SLASH_DATE_RE = re.compile(
    r"(?<![A-Za-z0-9./])(\d{4})/(\d{1,2})/(\d{1,2})(?![A-Za-z0-9./])"
)

#: 明确单日相对时间词（高置信 0.85）
_SINGLE_DAY_REL_RE = re.compile(
    r"(?:大前天|前天|昨天|今天|今日|昨日|前日|"
    r"[0-9一二两三四五六七八九十]+\s*天前|"
    r"\bday\s+before\s+yesterday\b|\byesterday\b|\btoday\b|\b\d+\s+days?\s+ago\b)",
    re.IGNORECASE,
)

#: 明确区间相对时间词（周/月/去年，高置信 0.75；刻意排除无锚点的泛“今年/本月目标”误判风险时保留周/月/去年）
_PERIOD_REL_RE = re.compile(
    r"(?:上上周|上周|本周|这周|上个月|上月|前年|去年|"
    r"[0-9一二两三四五六七八九十]+\s*(?:周前|个月前)|"
    r"\bweek\s+before\s+last\b|\blast\s+week\b|\bthis\s+week\b|"
    r"\blast\s+month\b|\blast\s+year\b|\b\d+\s+(?:weeks?|months?)\s+ago\b)",
    re.IGNORECASE,
)

#: 纯寒暄/确认套话（必然性硬丢弃；支持组合拆分如「好的收到」「嗯嗯谢谢」）
_LOW_NECESSITY_TOKENS = frozenset({
    "好的", "好", "收到", "知道了", "明白", "没问题", "谢谢", "感谢", "不客气",
    "嗯", "嗯嗯", "哦", "行", "可以", "同意", "了解", "你好", "再见", "晚安", "哈", "哈哈",
    "ok", "okay", "thanks", "thank", "you", "got", "it", "sure", "yes", "no", "hello", "hi",
})

#: 纯元话语/无长期价值噪声（选择性硬丢弃）
_LOW_SELECTIVITY_PATTERNS = (
    re.compile(r"^(?:用户|助手)(?:发送|发了|回复|说了|问了)(?:一条|了)?(?:消息|问题|内容|对话)$"),
    re.compile(r"^(?:user|assistant)\s+(?:sent|replied|asked|said)\s+(?:a\s+)?(?:message|question|reply)$", re.I),
)

#: 去标点空白（用于必然性有效字数判断）
_STRIP_NOISE_RE = re.compile(r"[\s，。！？、；：,.!?;:~～…—\-_'\"“”‘’()（）\[\]【】]+")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def eventTimeExtractEnabled() -> bool:
    """主写确定性事件时间抽取开关：默认 on；显式 0/off/false/no/disabled 关闭。"""
    raw = os.environ.get(EVENT_TIME_EXTRACT_ENV, "1").strip().lower()
    return raw not in ("0", "off", "false", "no", "disabled")


def parseIsoMoment(value: Any) -> Optional[datetime]:
    """宽容解析 ISO-8601 / YYYY-MM-DD / YYYY/M/D 时刻并归一到 UTC；非法返回 None。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00")
    if len(normalized) == 10 and normalized[4] == "-" and normalized[7] == "-":
        try:
            dt = datetime.strptime(normalized, "%Y-%m-%d")
        except ValueError:
            return None
        return dt.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    if not (_MIN_VALID_YEAR <= dt.year <= _MAX_VALID_YEAR):
        return None
    return dt


def _isoUtc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _clampConfidence(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        num = float(default)
    if num < 0.0:
        return 0.0
    if num > 1.0:
        return 1.0
    return round(num, 4)


def hasTemporalCue(text: str) -> bool:
    """判断源文本是否包含任何显式或相对时间线索（防臆造门单源）。"""
    return bool(_TEMPORAL_CUE_RE.search(str(text or "")))


def _buildResult(
    *,
    occurredAt: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    confidence: float = 0.0,
    source: str = "none",
    reason: str = "no_date",
    candidateOccurredAt: Optional[str] = None,
) -> Dict[str, Any]:
    conf = _clampConfidence(confidence)
    applied = bool(occurredAt) and conf >= EVENT_TIME_HIGH_CONFIDENCE and reason == "ok"
    return {
        "occurredAt": occurredAt if applied else None,
        "start": start if applied else None,
        "end": end if applied else None,
        "confidence": conf,
        "source": source,
        "applied": applied,
        "reason": reason,
        "candidateOccurredAt": candidateOccurredAt or occurredAt,
    }


def _matchAbsoluteDate(text: str) -> Optional[Tuple[datetime, Optional[datetime], float]]:
    """匹配精确绝对日期，返回 (startDt, endDt, confidence)；无合法匹配返回 None。"""
    m = _ISO_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (_MIN_VALID_YEAR <= y <= _MAX_VALID_YEAR):
            return None
        if m.group(4) is not None:
            hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
            tzRaw = m.group(7)
            try:
                if tzRaw:
                    iso = f"{y:04d}-{mo:02d}-{d:02d}T{hh:02d}:{mm:02d}:{ss:02d}{tzRaw}"
                    dt = parseIsoMoment(iso)
                else:
                    dt = datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc)
            except ValueError:
                return None
        else:
            try:
                dt = datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
            except ValueError:
                return None
        if dt is None:
            return None
        endDt = dt if m.group(4) is not None else dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt, endDt, 0.95

    m = _CN_ABS_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (_MIN_VALID_YEAR <= y <= _MAX_VALID_YEAR):
            return None
        try:
            if m.group(4) is not None:
                hh, mm, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
                dt = datetime(y, mo, d, hh, mm, ss, tzinfo=timezone.utc)
                endDt = dt
            else:
                dt = datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
                endDt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        except ValueError:
            return None
        return dt, endDt, 0.95

    m = _SLASH_DATE_RE.search(text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if not (_MIN_VALID_YEAR <= y <= _MAX_VALID_YEAR):
            return None
        try:
            dt = datetime(y, mo, d, 0, 0, 0, tzinfo=timezone.utc)
        except ValueError:
            return None
        endDt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
        return dt, endDt, 0.92

    return None


def extractEventTimeFromText(
    text: str,
    *,
    referenceTime: Optional[datetime] = None,
) -> Dict[str, Any]:
    """从正文确定性抽取事件时间（零 LLM；保守优先、低置信绝不写 occurred_at）。"""
    body = str(text or "").strip()
    if not body:
        return _buildResult(source="none", reason="no_date")

    hasVague = bool(_VAGUE_TIME_RE.search(body))
    absMatch = _matchAbsoluteDate(body)
    if absMatch is not None:
        startDt, endDt, conf = absMatch
        startIso = _isoUtc(startDt)
        endIso = _isoUtc(endDt)
        if hasVague:
            # 含「大概/左右」等不确定修饰：降为低置信，绝不臆造精确事件时刻
            return _buildResult(
                occurredAt=None,
                start=None,
                end=None,
                confidence=min(conf, 0.5),
                source="rule",
                reason="vague_time",
                candidateOccurredAt=startIso,
            )
        return _buildResult(
            occurredAt=startIso,
            start=startIso,
            end=endIso,
            confidence=conf,
            source="rule",
            reason="ok",
        )

    if hasVague:
        return _buildResult(
            confidence=0.3,
            source="rule",
            reason="vague_time",
        )

    # 相对日期复用 T3 单源 parse_relative_time_window，不复制第二份规则表；
    # 仅对明确的单日/周/月/去年锚点赋高置信，防“五月天”“今年计划”等泛词误报。
    isSingleDay = bool(_SINGLE_DAY_REL_RE.search(body))
    isPeriod = False if isSingleDay else bool(_PERIOD_REL_RE.search(body))
    if isSingleDay or isPeriod:
        from neurova.cognitive_layers.memory_layer.temporal_query_parser import (
            parse_relative_time_window,
        )

        ref = referenceTime or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        window = parse_relative_time_window(body, now=ref)
        if window is not None:
            startDt, endDt = window
            startIso = _isoUtc(startDt)
            endIso = _isoUtc(endDt)
            return _buildResult(
                occurredAt=startIso,
                start=startIso,
                end=endIso,
                confidence=0.85 if isSingleDay else 0.75,
                source="rule",
                reason="ok",
            )

    return _buildResult(source="none", reason="no_date")


def resolveEventTimePayload(
    rawEventTime: Any,
    *,
    sourceText: str = "",
    fallbackEventTime: str = "",
    referenceTime: Optional[datetime] = None,
    enforceGrounding: bool = True,
) -> Dict[str, Any]:
    """解析并门控结构化 eventTime（兼兼容旧 event_time），输出统一结构。

    - 结构化输入支持 ``{occurredAt?, start?, end?, confidence}``；
    - 仅当日期合法、非模糊、通过源文本防臆造检查且 ``confidence >= EVENT_TIME_HIGH_CONFIDENCE``
      时 ``applied=True`` 并给出 ``occurredAt``；否则 ``applied=False`` 且 ``occurredAt=None``。
    """
    ref = referenceTime or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)

    hasStructured = isinstance(rawEventTime, dict)
    legacyText = str(fallbackEventTime or "").strip()

    if hasStructured:
        rawOcc = str(
            rawEventTime.get("occurredAt")
            or rawEventTime.get("occurred_at")
            or rawEventTime.get("start")
            or ""
        ).strip()
        rawStart = str(rawEventTime.get("start") or "").strip()
        rawEnd = str(rawEventTime.get("end") or "").strip()
        rawConf = _clampConfidence(rawEventTime.get("confidence"), default=0.0)
        source = str(rawEventTime.get("source") or "llm").strip() or "llm"

        if not rawOcc and not rawStart and not rawEnd:
            return _buildResult(confidence=0.0, source="none", reason="no_date")

        occDt = parseIsoMoment(rawOcc) if rawOcc else None
        startDt = parseIsoMoment(rawStart) if rawStart else None
        endDt = parseIsoMoment(rawEnd) if rawEnd else None
        if occDt is None and startDt is not None:
            occDt = startDt
        if occDt is None:
            return _buildResult(
                confidence=0.0,
                source=source,
                reason="invalid_date",
                candidateOccurredAt=rawOcc or rawStart,
            )
        if startDt is not None and endDt is not None and endDt < startDt:
            return _buildResult(
                confidence=0.0,
                source=source,
                reason="invalid_date",
                candidateOccurredAt=_isoUtc(occDt),
            )

        occIso = _isoUtc(occDt)
        startIso = _isoUtc(startDt) if startDt is not None else occIso
        endIso = _isoUtc(endDt) if endDt is not None else None

        # 防臆造门：源文本非空时，若源文本无任何时间线索 → 判定为模型臆造日期
        body = str(sourceText or "").strip()
        if enforceGrounding and body:
            hasVague = bool(_VAGUE_TIME_RE.search(body))
            absInSource = _matchAbsoluteDate(body) is not None
            if hasVague and not absInSource:
                return _buildResult(
                    confidence=min(rawConf, 0.3),
                    source=source,
                    reason="vague_time",
                    candidateOccurredAt=occIso,
                )
            if not hasTemporalCue(body):
                return _buildResult(
                    confidence=min(rawConf, 0.15),
                    source=source,
                    reason="ungrounded_date",
                    candidateOccurredAt=occIso,
                )

        if rawConf < EVENT_TIME_HIGH_CONFIDENCE:
            return _buildResult(
                confidence=rawConf,
                source=source,
                reason="low_confidence",
                candidateOccurredAt=occIso,
            )

        return _buildResult(
            occurredAt=occIso,
            start=startIso,
            end=endIso,
            confidence=rawConf,
            source=source,
            reason="ok",
        )

    if legacyText:
        occDt = parseIsoMoment(legacyText)
        if occDt is None:
            return _buildResult(
                confidence=0.0,
                source="llm_legacy",
                reason="invalid_date",
                candidateOccurredAt=legacyText,
            )
        occIso = _isoUtc(occDt)
        endIso = _isoUtc(occDt.replace(hour=23, minute=59, second=59, microsecond=999999))
        body = str(sourceText or "").strip()
        # 兼容旧扁平 event_time 协议：仅当源文本明确只含模糊词时拒写；
        # 未含结构化 eventTime 的旧调用方（含既有测试桩）保持向后兼容。
        if enforceGrounding and body:
            hasVague = bool(_VAGUE_TIME_RE.search(body))
            absInSource = _matchAbsoluteDate(body) is not None
            if hasVague and not absInSource:
                return _buildResult(
                    confidence=0.3,
                    source="llm_legacy",
                    reason="vague_time",
                    candidateOccurredAt=occIso,
                )
        return _buildResult(
            occurredAt=occIso,
            start=occIso,
            end=endIso,
            confidence=0.8,
            source="llm_legacy",
            reason="ok",
        )

    return _buildResult(source="none", reason="no_date")


def resolvePrimaryWriteEventTime(
    *,
    content: str,
    explicitOccurredAt: Any = None,
    mentionedAt: datetime,
    metadata: Optional[Dict[str, Any]] = None,
) -> Tuple[datetime, Optional[Dict[str, Any]]]:
    """主写链路唯一事件时间解析入口（供 MemoryManager.remember 消费）。

    返回 ``(occurredAtDt, eventTimeMetaOrNone)``：
    - 显式传入 ``explicitOccurredAt`` → 优先使用调用方值；
    - ``metadata["eventTime"]`` 存在 → 按结构化置信门解析（低置信退回 ``mentionedAt``）；
    - 否则在 ``eventTimeExtractEnabled()`` 开启时对正文做零 LLM 确定性抽取：
      - 高置信 → 写 ``occurredAtDt`` + 返回 ``eventTime`` 摘要（含 ``eventTimeConfidence``）；
      - 低置信/模糊 → 退回 ``mentionedAt`` + 返回低置信摘要（``applied=False``）；
      - 无日期 → 退回 ``mentionedAt`` 且返回 ``None``（不污染无日期记忆）。
    """
    explicitDt = parseIsoMoment(explicitOccurredAt)
    if explicitDt is not None:
        rawMetaEvent = (metadata or {}).get("eventTime")
        if isinstance(rawMetaEvent, dict):
            resolved = resolveEventTimePayload(
                rawMetaEvent,
                sourceText="",
                referenceTime=mentionedAt,
                enforceGrounding=False,
            )
            resolved["occurredAt"] = _isoUtc(explicitDt)
            resolved["applied"] = True
            resolved["reason"] = "ok"
            return explicitDt, resolved
        return explicitDt, None

    rawMetaEvent = (metadata or {}).get("eventTime")
    if isinstance(rawMetaEvent, dict):
        resolved = resolveEventTimePayload(
            rawMetaEvent,
            sourceText="",
            referenceTime=mentionedAt,
            enforceGrounding=False,
        )
        if resolved["applied"] and resolved["occurredAt"]:
            occDt = parseIsoMoment(resolved["occurredAt"])
            if occDt is not None:
                return occDt, resolved
        return mentionedAt, resolved

    if not eventTimeExtractEnabled():
        return mentionedAt, None

    extracted = extractEventTimeFromText(content, referenceTime=mentionedAt)
    if extracted["applied"] and extracted["occurredAt"]:
        occDt = parseIsoMoment(extracted["occurredAt"])
        if occDt is not None:
            return occDt, extracted
    if extracted["confidence"] > 0.0:
        return mentionedAt, extracted
    return mentionedAt, None


def _detectLanguageFamily(text: str) -> str:
    """判定文本主要语系：'zh' / 'en' / 'mixed' / 'unknown'。"""
    body = str(text or "")
    cjkCount = len(_CJK_RE.findall(body))
    latinWords = len(_LATIN_WORD_RE.findall(body))
    if cjkCount >= 4 and cjkCount >= latinWords:
        return "zh"
    if latinWords >= 3 and cjkCount == 0:
        return "en"
    return "mixed"


def _isLowNecessity(content: str) -> bool:
    cleaned = _STRIP_NOISE_RE.sub("", content)
    if len(cleaned) < MIN_NECESSITY_CHARS:
        return True
    normalized = _STRIP_NOISE_RE.sub(" ", content.lower()).strip()
    if not normalized:
        return True
    # 英文按词切分，中文按最长寒暄词剥离：全句仅由纯寒暄/确认词组成 → 低必然性丢弃
    tokens = normalized.split()
    if all(tok in _LOW_NECESSITY_TOKENS for tok in tokens):
        return True
    rem = cleaned.lower()
    for phrase in sorted((t for t in _LOW_NECESSITY_TOKENS if not t.isascii()), key=len, reverse=True):
        rem = rem.replace(phrase, "")
    if not rem:
        return True
    return False


def _isLowSelectivity(content: str) -> bool:
    stripped = str(content or "").strip().rstrip("。.!！")
    return any(pattern.match(stripped) for pattern in _LOW_SELECTIVITY_PATTERNS)


def evaluateDistillQuality(
    candidate: Dict[str, Any],
    *,
    sourceText: str = "",
    referenceTime: Optional[datetime] = None,
) -> Dict[str, Any]:
    """写入质量六维单源校验器（蒸馏输出必经，不满足则丢弃或显式降级 pending_review）。"""
    content = str(candidate.get("content") or "").strip()
    category = str(candidate.get("category") or "").strip().lower()
    issues: List[str] = []
    shouldDrop = False
    shouldDowngrade = False

    # 1. 必然性（necessity）
    necessityOk = not _isLowNecessity(content)
    if not necessityOk:
        shouldDrop = True
        issues.append("low_necessity")

    # 2. 选择性（selectivity）
    selectivityOk = necessityOk and not _isLowSelectivity(content)
    if not selectivityOk:
        shouldDrop = True
        if "low_selectivity" not in issues:
            issues.append("low_selectivity")

    # 3. 归属说话人（attribution）
    rawSpeaker = str(candidate.get("speaker") or "").strip().lower()
    speakerDefaulted = False
    if not rawSpeaker:
        speaker = "assistant" if content.startswith("助手建议") else "user"
        speakerDefaulted = True
        attributionOk = True
    elif rawSpeaker not in VALID_SPEAKER_ATTRIBUTIONS:
        speaker = "unknown"
        attributionOk = False
        shouldDowngrade = True
        issues.append("invalid_speaker")
    else:
        speaker = rawSpeaker
        attributionOk = True
    # 助手的话不能被错归为用户偏好
    if speaker == "assistant" and (
        category in ("preference", "user_preference")
        or content.startswith(("用户偏好", "用户喜欢"))
    ):
        attributionOk = False
        shouldDowngrade = True
        if "attribution_mismatch" not in issues:
            issues.append("attribution_mismatch")

    # 4. 不臆造日期（no_invention）+ 结构化 eventTime 门控
    eventTime = resolveEventTimePayload(
        candidate.get("eventTime"),
        sourceText=sourceText,
        fallbackEventTime=str(candidate.get("event_time") or ""),
        referenceTime=referenceTime,
        enforceGrounding=True,
    )
    noInventionOk = eventTime["reason"] not in ("ungrounded_date", "invalid_date")
    if not noInventionOk:
        shouldDowngrade = True
        if eventTime["reason"] not in issues:
            issues.append(eventTime["reason"])

    # 5. 原语言（language）
    srcLang = _detectLanguageFamily(sourceText)
    candLang = _detectLanguageFamily(content)
    languageOk = not (
        (srcLang == "zh" and candLang == "en")
        or (srcLang == "en" and candLang == "zh")
    )
    if not languageOk:
        shouldDrop = True
        issues.append("language_mismatch")

    # 6. 置信度（confidence）
    rawConf = candidate.get("confidence")
    confidenceDefaulted = rawConf is None or rawConf == ""
    confidence = _clampConfidence(rawConf, default=0.8 if confidenceDefaulted else 0.0)
    confidenceOk = True
    if confidence < DISTILL_DROP_CONFIDENCE:
        confidenceOk = False
        shouldDrop = True
        issues.append("confidence_too_low")
    elif confidence < DISTILL_REVIEW_CONFIDENCE:
        confidenceOk = False
        shouldDowngrade = True
        issues.append("low_confidence")

    disposition = "drop" if shouldDrop else ("pending_review" if shouldDowngrade else "pass")
    dimensions = {
        "necessity": necessityOk,
        "selectivity": selectivityOk,
        "attribution": attributionOk,
        "no_invention": noInventionOk,
        "language": languageOk,
        "confidence": confidenceOk,
    }
    return {
        "disposition": disposition,
        "issues": issues,
        "dimensions": dimensions,
        "speaker": speaker,
        "speakerDefaulted": speakerDefaulted,
        "confidence": confidence,
        "confidenceDefaulted": confidenceDefaulted,
        "eventTime": eventTime,
    }
