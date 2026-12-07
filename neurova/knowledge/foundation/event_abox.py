# -*- coding: utf-8 -*-
"""AH-6 E2：文档片段的事件 ABox 投影（单点身份/内容/三态门控）。

身份 = `event:{sha256(knowledge_id)[:16]}#c:{chunk_index}#s:{sha256(full_chunk)[:16]}`；
label 由键派生，不把 chunk 文本当身份。事件事实只写 `hasParticipant/hasTime`，
全部 `record_kind='event'`，经唯一咽喉（admission）落地；普通读面默认排除。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import time
from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

PARTICIPANT_PREDICATE = "hasParticipant"
TIME_PREDICATE = "hasTime"
_EVENT_PREFIX = "event:"
_ISO_TIME_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2}[-/]\d{1,2}[-/]\d{1,2}"
    r"(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)(?!\d)")
_CN_DATE_RE = re.compile(r"((?:19|20)\d{2}年\d{1,2}月\d{1,2}日)")
# 非参与者类型：抽象概念/属性不是"发生的事"的参与者；无类型实体保持兼容（旧抽取）。
NON_PARTICIPANT_TYPES = frozenset({"concept", "property", "time", "date",
                                   "document", "object"})
_PRONOUN_PARTICIPANTS = frozenset({"you", "it"})
# 这些类型默认只收专名：小写通名/短语（bank/hall/head/thought/little door）不是事件角色。
_PROPER_SHAPE_TYPES = frozenset({"location", "place", "entity", "event"})


def _participantTypeAllowed(label: str, entityType: str) -> bool:
    kind = str(entityType or "").strip().lower()
    if kind in NON_PARTICIPANT_TYPES:
        return False
    if not kind or kind in _PROPER_SHAPE_TYPES:
        # 无类型/通用实体/地点/事件：只收专名形状；小写通名/短语不是事件角色。
        core = re.sub(r"^(the|a|an)\s+", "", str(label or "").strip(), flags=re.I)
        if core and core[0].isascii() and core[0].islower():
            return False
    return True


def eventKeyFor(knowledgeId: str, chunkIndex: Any, chunkText: str) -> str:
    id16 = hashlib.sha256(str(knowledgeId or "").encode("utf-8")).hexdigest()[:16]
    try:
        index = int(chunkIndex)
    except (TypeError, ValueError):
        index = 0
    sha16 = hashlib.sha256(str(chunkText or "").encode("utf-8")).hexdigest()[:16]
    return "%s%s#c:%d#s:%s" % (_EVENT_PREFIX, id16, index, sha16)


def eventLabelFor(externalKey: str) -> str:
    key = str(externalKey or "")
    if key.startswith(_EVENT_PREFIX):
        key = key[len(_EVENT_PREFIX):]
    parts = key.replace("#", " ").split()
    return "事件#" + "#".join(parts)


def eventFactContent(externalKey: str, predicate: str, objectTerm: str,
                     qualifier: Dict[str, Any]) -> str:
    canonical = json.dumps(qualifier or {}, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"))
    return "%s|%s|%s|%s" % (externalKey, predicate, objectTerm, canonical)


def _normalizeTime(raw: str) -> Optional[str]:
    text = str(raw or "").strip()
    cn = _CN_DATE_RE.fullmatch(text)
    if cn:
        year, month, day = re.findall(r"\d+", text)
        text = "%04d-%02d-%02d" % (int(year), int(month), int(day))
    else:
        text = text.replace("/", "-")
    try:
        if "T" in text or " " in text:
            value = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return value.isoformat()
        value = datetime.date.fromisoformat(text)
        return value.isoformat()
    except ValueError as exc:
        logger.debug("日期解析失败，按无值处理: %s (%s)", text, exc)
        return None


def extractAbsoluteTimes(text: str) -> List[str]:
    found = set()
    for match in _ISO_TIME_RE.finditer(str(text or "")):
        normalized = _normalizeTime(match.group(1))
        if normalized:
            found.add(normalized)
    for match in _CN_DATE_RE.finditer(str(text or "")):
        normalized = _normalizeTime(match.group(1))
        if normalized:
            found.add(normalized)
    return sorted(found)


def _chunksOf(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    chunks = list(item.get("chunks") or [])
    if chunks:
        return chunks
    return [{"index": 0, "content": str(item.get("content") or "")}]


def buildEventCandidates(item: Dict[str, Any], data: Dict[str, Any],
                         contentItems: Optional[List[Dict[str, Any]]] = None
                         ) -> List[Dict[str, Any]]:
    """按完整 chunks 构建事件候选；实体引用映射到 chunk，时间取文中绝对日期。"""
    chunks = _chunksOf(item)
    firstChunkIndex = 0
    if chunks:
        try:
            firstChunkIndex = int(chunks[0].get("index") if chunks[0].get("index") is not None else 0)
        except (TypeError, ValueError):
            firstChunkIndex = 0
    refToChunk = {}
    for entry in contentItems or []:
        try:
            refToChunk[int(entry.get("id"))] = entry.get("chunk_index")
        except (TypeError, ValueError):
            continue
    participantsByChunk: Dict[int, List[str]] = {}
    for entity in (data or {}).get("entities") or []:
        if not isinstance(entity, dict):
            continue
        label = str(entity.get("label") or "").strip()
        if not label or label.lower() in _PRONOUN_PARTICIPANTS:
            continue
        entityType = str(entity.get("type") or "").strip()
        if not _participantTypeAllowed(label, entityType):
            continue
        # 角色闸：只有 actor/location 能当事件参与者；other（如忽然的 thought/
        # 桌子/书）不是这件事的参与者。无 role 的旧抽取保持兼容（有类型才过滤）。
        role = str(entity.get("role") or "").strip().lower()
        if role and role not in ("actor", "location"):
            continue
        refs = entity.get("references") or []
        if refs:
            chunkIndexes = []
            for ref in refs:
                try:
                    chunkIndex = refToChunk.get(int(ref))
                except (TypeError, ValueError):
                    chunkIndex = None
                if chunkIndex is not None:
                    chunkIndexes.append(int(chunkIndex))
        else:
            # v1 抽取无 references：单 chunk/首 chunk 兜底；多 chunk 的精确归属
            # 仍由逐字接地过滤兜住（label 不在该 chunk 原文就不进参与者）。
            chunkIndexes = [firstChunkIndex]
        for chunkIndex in chunkIndexes:
            bucket = participantsByChunk.setdefault(chunkIndex, [])
            if label not in bucket:
                bucket.append(label)

    knowledgeId = str(item.get("knowledge_id") or "")
    candidates = []
    for position, chunk in enumerate(chunks):
        index = chunk.get("index")
        try:
            chunkIndex = int(index) if index is not None else position
        except (TypeError, ValueError):
            chunkIndex = position
        text = str(chunk.get("content") or "")
        chunkLower = text.lower()
        # 逐字接地：参与者 label 必须出现在本 chunk 原文；模型给出的描述性短语
        # （Alice's later reflection / speaking）不是原文实体，剔除。
        participants = [p for p in (participantsByChunk.get(chunkIndex) or [])
                        if p.lower() in chunkLower]
        times = extractAbsoluteTimes(text)
        if not participants and not times:
            continue
        key = eventKeyFor(knowledgeId, chunkIndex, text)
        candidates.append({
            "external_key": key,
            "label": eventLabelFor(key),
            "chunk_index": chunkIndex,
            "participants": participants,
            "times": times,
            "text": text,
            "char_start": chunk.get("char_start"),
            "char_end": chunk.get("char_end"),
        })
    return candidates


def _assertion(item: Dict[str, Any], statement: str,
               candidate: Dict[str, Any]) -> Dict[str, Any]:
    assertion = {
        "actorType": "pipeline", "actorId": "event-abox",
        "mediumRef": "entry:%s" % str(item.get("knowledge_id") or ""),
        "statementText": statement,
    }
    if candidate.get("char_start") is not None and candidate.get("char_end") is not None:
        assertion["sourceSpan"] = {
            "start": int(candidate["char_start"]),
            "end": int(candidate["char_end"]),
            "chunks": [candidate["chunk_index"]],
        }
    return assertion


def _inc(metric: Any, mode: str, amount: int = 1) -> None:
    try:
        metric.labels(mode=mode).inc(amount)
    except Exception as exc:  # noqa: BLE001 - 指标故障不影响事件写入
        logger.debug("event_abox 指标自增失败: %s", exc)


def _incReason(metric: Any, reason: str) -> None:
    try:
        metric.labels(reason=reason).inc()
    except Exception as exc:  # noqa: BLE001
        logger.debug("event_abox 原因指标自增失败: %s", exc)


def _incOutcome(metric: Any, outcome: str) -> None:
    try:
        metric.labels(outcome=outcome).inc()
    except Exception as exc:  # noqa: BLE001
        logger.debug("event_abox 结果指标自增失败: %s", exc)


def _observe(metric: Any, mode: str, phase: str, seconds: float) -> None:
    try:
        metric.labels(mode=mode, phase=phase).observe(seconds)
    except Exception as exc:  # noqa: BLE001
        logger.debug("event_abox 时延观测失败: %s", exc)



def eventsForEntry(store: Any, agentId: str, tenantId: str,
                   knowledgeId: str) -> List[Dict[str, Any]]:
    """按 entry 的最小事件读面（E2b）：租户严格、只回 active、带 span。

    返回按 chunk_index 排序的事件列表；每个事件含 participants/times 与逐事实
    {fact_id,predicate,object,source_span}。空租户显式拒绝，不退化全租户查询。
    """
    from neurova.core.tenant_scope import requireTenant, tenant_sql_where

    tenant = requireTenant(tenantId)
    agent = str(agentId or "").strip()
    if not agent:
        raise ValueError("agent_required")
    kid = str(knowledgeId or "").strip()
    if not kid:
        return []
    id16 = hashlib.sha256(kid.encode("utf-8")).hexdigest()[:16]
    prefix = "%s%s#" % (_EVENT_PREFIX, id16)
    tenantClause, tenantParams = tenant_sql_where(tenant)
    with store._lock:
        rows = store._conn.execute(
            "SELECT subject_key, external_key, canonical_label FROM knowledge_subjects"
            " WHERE agent_id = ? AND %s AND external_key LIKE ?"
            " ORDER BY external_key" % tenantClause,
            (agent, *tenantParams, prefix + "%")).fetchall()
    events = []
    for row in rows:
        facts = store.factsForSubject(row["subject_key"], includeEvents=True)
        participants: List[str] = []
        times: List[str] = []
        factItems = []
        for fact in facts:
            if str(fact.get("status") or "") != "active":
                continue
            predicate = str(fact.get("predicate_term_id") or "")
            objectTerm = str(fact.get("object_term") or "")
            if predicate not in (PARTICIPANT_PREDICATE, TIME_PREDICATE):
                continue
            span = {}
            for assertion in store.assertions(fact["fact_id"]):
                if assertion.get("source_span"):
                    span = assertion["source_span"]
                    break
            factItems.append({
                "fact_id": fact["fact_id"], "predicate": predicate,
                "object": objectTerm, "source_span": span,
            })
            if predicate == PARTICIPANT_PREDICATE and objectTerm not in participants:
                participants.append(objectTerm)
            if predicate == TIME_PREDICATE and objectTerm not in times:
                times.append(objectTerm)
        match = re.search(r"#c:(\d+)#", str(row["external_key"] or ""))
        events.append({
            "external_key": str(row["external_key"]),
            "label": str(row["canonical_label"]),
            "chunk_index": int(match.group(1)) if match else 0,
            "participants": participants,
            "times": sorted(times),
            "facts": factItems,
        })
    events.sort(key=lambda event: (event["chunk_index"], event["external_key"]))
    return events


def projectEventAbox(item: Dict[str, Any], data: Dict[str, Any],
                     contentItems: Optional[List[Dict[str, Any]]],
                     store: Any) -> Dict[str, Any]:
    """按 D-24 三态投影事件；off 零动作，shadow 只计数，on 经咽喉写入。"""
    from neurova.knowledge.graph_bridge import eventAboxMode, eventAboxTenants

    mode = eventAboxMode()
    summary = {"mode": mode, "events": 0, "participants": 0, "times": 0,
               "retracted": 0, "dropped": 0, "rebuildSame": 0,
               "rebuildChanged": 0, "skippedTenant": 0}
    if mode == "off":
        return summary
    from neurova.core.metrics import get_metrics

    metrics = get_metrics()
    _inc(metrics.event_abox_triggers_total, mode)
    if not bool(item.get("tenant_explicit")):
        summary["dropped"] = 1
        _incReason(metrics.event_abox_dropped_total, "tenant_missing")
        return summary
    tenant = str(item.get("tenant_id") or "").strip()
    if not tenant:
        summary["dropped"] = 1
        _incReason(metrics.event_abox_dropped_total, "tenant_missing")
        return summary
    whitelist = eventAboxTenants()
    if whitelist and tenant not in whitelist:
        summary["skippedTenant"] = 1
        _incReason(metrics.event_abox_dropped_total, "tenant_not_whitelisted")
        return summary
    agent = str(item.get("agent_id") or "default")
    buildStart = time.perf_counter()
    candidates = buildEventCandidates(item, data, contentItems)
    _observe(metrics.event_abox_duration_seconds, mode, "build",
             time.perf_counter() - buildStart)
    summary["events"] = len(candidates)
    summary["participants"] = sum(len(c["participants"]) for c in candidates)
    summary["times"] = sum(len(c["times"]) for c in candidates)

    _inc(metrics.event_abox_events_total, mode, summary["events"])
    _inc(metrics.event_abox_participants_total, mode, summary["participants"])
    _inc(metrics.event_abox_times_total, mode, summary["times"])
    if not candidates:
        summary["dropped"] = 1
        _incReason(metrics.event_abox_dropped_total, "no_payload")
        logger.info("event_abox(%s): %s", mode, summary)
        return summary
    if mode == "shadow":
        logger.info("event_abox(shadow): %s", summary)
        return summary

    from neurova.knowledge.foundation.admission import (
        AdmissionRequest,
        productionAdmissionGate,
    )

    writeStart = time.perf_counter()
    gate = productionAdmissionGate(store, toolVersion="event-abox")

    def _request(candidate: Dict[str, Any], predicate: str, objectTerm: str,
                 qualifier: Dict[str, Any]) -> Any:
        statement = "%s %s %s" % (candidate["label"], predicate, objectTerm)
        content = eventFactContent(candidate["external_key"], predicate,
                                   objectTerm, qualifier)
        # 事件内容含身份键（合成标识符），不是抽取原文；证据面把合成内容一并声明，
        # 否则逐字可核闸会把键段当"编造"。chunk 原文仍在前，审计可回看。
        return AdmissionRequest(
            agentId=agent, tenantId=tenant, subjectLabel=candidate["label"],
            subjectExternalKey=candidate["external_key"],
            subjectTypeTermId="Event", predicateTermId=predicate,
            objectTerm=objectTerm, qualifier=qualifier,
            content=content,
            recordKind="event", strictTenant=True,
            assertions=[_assertion(item, statement, candidate)],
            evidenceText=candidate["text"] + chr(10) + content,
            activityKind="extract", activityBasis="ah6-event-abox",
        )

    for candidate in candidates:
        existing = store.findSubjectByExternalKey(agent, tenant,
                                                  candidate["external_key"])
        if existing:
            keepParticipants = set(candidate["participants"])
            keepTimes = set(candidate["times"])
            activeFacts = [f for f in store.factsForSubject(existing, includeEvents=True)
                           if str(f.get("status") or "") == "active"]
            oldParticipants = {str(f.get("object_term") or "") for f in activeFacts
                               if str(f.get("predicate_term_id") or "") == PARTICIPANT_PREDICATE}
            oldTimes = {str(f.get("object_term") or "") for f in activeFacts
                        if str(f.get("predicate_term_id") or "") == TIME_PREDICATE}
            if oldParticipants == keepParticipants and oldTimes == keepTimes:
                summary["rebuildSame"] += 1
                _incOutcome(metrics.event_abox_rebuild_same_total, "same")
            else:
                summary["rebuildChanged"] += 1
                _incOutcome(metrics.event_abox_rebuild_same_total, "changed")
            for fact in activeFacts:
                predicate = str(fact.get("predicate_term_id") or "")
                objectTerm = str(fact.get("object_term") or "")
                stale = (
                    (predicate == PARTICIPANT_PREDICATE and objectTerm not in keepParticipants)
                    or (predicate == TIME_PREDICATE and objectTerm not in keepTimes)
                )
                if stale:
                    store.retract(fact["fact_id"], reason="event-abox re-extract")
                    summary["retracted"] += 1
                    _inc(metrics.event_abox_retracted_total, mode)
        requests = []
        for participant in candidate["participants"]:
            requests.append(_request(candidate, PARTICIPANT_PREDICATE, participant,
                                     {"participant": participant}))
        for timeValue in candidate["times"]:
            requests.append(_request(candidate, TIME_PREDICATE, timeValue,
                                     {"time": timeValue}))
        if requests:
            findings = gate.admitBatch(requests)
            failed = [f for f in findings if not f.get("ok")]
            if failed:
                logger.warning("event_abox: 批量落定失败 %d 条: %s",
                               len(failed), failed[:2])
    _observe(metrics.event_abox_duration_seconds, mode, "write",
             time.perf_counter() - writeStart)
    logger.info("event_abox(on): %s", summary)
    return summary
