# -*- coding: utf-8 -*-
"""RAG 评估数据集自动出题。

锚点=可见知识条目的块（`knowledge_id#chunk_index`），上下文取锚块+同条目
邻块窗口。依赖形态用"同条目邻块窗口"作邻居源——gold_chunk_ids 因此天然落在
条目内，**single 模式不生成跨条目题**，如实标注 limit 而非假装全覆盖。

`mode="cross_entry"`（M2，2026-12-09）：从 2–4 个条目抽事实，生成需要合并
≥2 个条目信息的题（同一主体的多属性、实体接力链、同属性并列），并配 ≥2 条
hard negative 诱饵（同主体错值/错日期、共享查询词换主体、换主体近重复）。
模板路径只读块文本与 id、不调用 LLM，供 CI 红绿与冻结重放；`llm_fn` 仅在
显式注入时作为可选润色路径（失败保留模板题并计数，不假成功）。默认
`mode="single"` 行为逐位不变。

llm_fn 注入式（生产端点装配默认 LLM）：single 模式无注入如实报错，不伪造题目；
LLM 输出经 json_repair 风格容错（剥代码栅栏/取首个 {...}）。
"""
from __future__ import annotations

import itertools
import random
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from neurova.core.logger import get_logger

logger = get_logger(__name__)

SINGLE_MODE = "single"
CROSS_ENTRY_MODE = "cross_entry"
MULTIHOP_CATEGORY = "multi_hop"
CROSS_ENTRY_SOURCE = "cross_entry"

#: 跨条目题最多合并的条目数（计划 §4 M2：采样 2–4 个条目）
_MAX_CROSS_ENTRIES = 4
#: 候选题上限：知识库过大时防止组合爆炸（超出后不再追加候选）
_MAX_CROSS_CANDIDATES = 2000
#: 每题 hard negative 上限（下限固定 2，见 `_pickDecoyChunks`）
_MAX_DECOYS = 3
#: 自包含题最短字符数（过短的问题无法脱离上下文理解）
_MIN_QUERY_CHARS = 6

#: 自包含检查的代词/指示词（命中即丢弃，不自动改写）
_PRONOUN_WORDS = (
    "他", "她", "它", "这个", "那个", "该", "其", "上述", "前者", "后者",
    "这里", "那里",
)
#: 询问对象是人时用"谁"，否则用"什么"
_PERSON_ATTRIBUTES = ("负责人", "联系人", "对接人", "经理", "主管", "导师", "老板")

#: 确定性事实抽取：`主体 的 属性 是/为 客体`。只抽有显式主体与属性的句子，
#: 抽不到就跳过——模板路径不猜事实。
_FACT_PATTERN = re.compile(
    r"(?P<subject>[^\s，。；：、（）()“”\"'的]{1,20}?)\s*的\s*"
    r"(?P<attribute>[^\s，。；：、（）()“”\"'的]{1,12}?)\s*(?:是|为)\s*"
    # value 必须止于行尾：少了 \r\n 排除会把下一条事实一起吞进 value，
    # 多行内容（端点 visible_items 只回 content）每块只剩 1 条事实、诱饵恒空。
    r"(?P<value>[^，。；：、（）()“”\"'\r\n]{1,40})"
)
#: 日期形态：`2026 年 3 月 5 日` / `3 月 5 日`（同主体错日期的 hard negative）
_DATE_PATTERN = re.compile(
    r"\d{4}\s*年(?:\s*\d{1,2}\s*月)?(?:\s*\d{1,2}\s*日)?|\d{1,2}\s*月\s*\d{1,2}\s*日"
)

PROMPT_TEMPLATE = (
    "你是知识库出题助手。基于下面给出的知识块内容，写一条**仅凭该内容即可回答**"
    "的问题和对应答案。要求：问题具体、答案简短（≤80字），不得引用块外信息。\n\n"
    "块内容（chunk_id={chunk_id}，标题《{title}》）：\n{context}\n\n"
    '仅输出 JSON：{{"question": "...", "answer": "..."}}'
)

CROSS_ENTRY_PROMPT_TEMPLATE = (
    "你是多跳检索出题助手。下面是一条跨条目问题与它的支持事实，请把问题改写成"
    "自然、自包含的中文问句：必须保留全部实体名，不得使用代词，不得引入支持事实"
    "之外的信息。\n\n问题：{query}\n支持事实：\n{facts}\n\n"
    '仅输出 JSON：{{"question": "..."}}'
)


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    """从 LLM 回复提取首个 JSON 对象（剥 ``` 栅栏）。"""
    if not text:
        return None
    cleaned = re.sub(r"```(?:json)?|```", "", text)
    m = re.search(r"\{.*\}", cleaned, re.S)
    if not m:
        return None
    try:
        import json

        obj = json.loads(m.group(0))
        return obj if isinstance(obj, dict) else None
    except Exception:  # noqa: BLE001
        return None


def generate_items(
    items: List[Dict[str, Any]],
    sample_n: int = 10,
    neighbors: int = 1,
    llm_fn: Optional[Callable[[str], str]] = None,
    rng_seed: Optional[int] = None,
    mode: str = SINGLE_MODE,
) -> Dict[str, Any]:
    """从可见知识条目出题（默认单条目；`cross_entry` 跨条目多跳）。

    Args:
        items: 知识条目列表（含 knowledge_id/title/chunks 或 content）
        sample_n: single=采样锚块数；cross_entry=最多产出题数
        neighbors: single 模式锚块上下文扩展的同条目左右邻块数（0–10）
        llm_fn: single 必填（None=如实拒绝）；cross_entry 可选（仅作润色）
        rng_seed: 采样随机种子（固定 seed 输出可复现）
        mode: `single`（默认，行为不变）或 `cross_entry`
    Returns:
        single: {generated, sampled, skipped, dataset:{name, items:[{query,
        gold_chunk_ids, gold_answer}]}} 或 {error}
        cross_entry: {mode, generated, sampled, skipped, discarded,
        llm_fallback, dataset:{name, mode, corpus, items:[{query,
        support_chunk_ids, decoy_chunk_ids, category, source}]}} 或 {error}
    """
    normalizedMode = str(mode or SINGLE_MODE).strip().lower()
    if normalizedMode == CROSS_ENTRY_MODE:
        return _generateCrossEntryItems(items, sample_n, llm_fn, rng_seed)
    if normalizedMode != SINGLE_MODE:
        return {
            "error": "未知出题模式：%r（支持 %s/%s）" % (mode, SINGLE_MODE, CROSS_ENTRY_MODE),
            "generated": 0,
            "sampled": 0,
            "skipped": 0,
        }
    if llm_fn is None:
        return {"error": "自动出题需要 LLM 通道（llm_fn 未注入/模型不可用），拒绝伪造题目"}

    rng = random.Random(rng_seed)
    anchors: List[Dict[str, Any]] = []  # {chunk_id, context, title}
    for it in items:
        kid = str(it.get("knowledge_id") or "")
        if not kid:
            continue
        chunks = it.get("chunks") or []
        title = str(it.get("title") or "")
        content = str(it.get("content") or "")
        for idx in range(len(chunks)):
            ch = chunks[idx]
            chunk_text = ch.get("content") or content[ch.get("char_start", 0): ch.get("char_end", 0)]
            if not str(chunk_text).strip():
                continue
            ctx_parts = []
            lo, hi = max(0, idx - neighbors), min(len(chunks), idx + neighbors + 1)
            for j in range(lo, hi):
                cj = chunks[j]
                t = cj.get("content") or content[cj.get("char_start", 0): cj.get("char_end", 0)]
                ctx_parts.append(str(t))
            anchors.append({
                "chunk_id": f"{kid}#{idx}",
                "title": title,
                "context": "\n".join(ctx_parts)[:4000],
            })

    if not anchors:
        return {"error": "可见知识条目中没有可出题的块", "generated": 0, "sampled": 0, "skipped": 0}

    rng.shuffle(anchors)
    picked = anchors[: max(0, int(sample_n))]
    out_items: List[Dict[str, Any]] = []
    skipped = 0
    for a in picked:
        prompt = PROMPT_TEMPLATE.format(chunk_id=a["chunk_id"], title=a["title"], context=a["context"])
        try:
            reply = llm_fn(prompt)
        except Exception as e:  # noqa: BLE001 - 单题 LLM 失败不中断批次
            logger.warning("自动出题 LLM 调用失败（跳过该块）: %s", e)
            skipped += 1
            continue
        parsed = _extract_json(reply or "")
        question = str((parsed or {}).get("question") or "").strip()
        answer = str((parsed or {}).get("answer") or "").strip()
        if not question:
            skipped += 1
            continue
        out_items.append({
            "query": question,
            "gold_chunk_ids": [a["chunk_id"]],
            "gold_answer": answer or None,
        })
    return {
        "generated": len(out_items),
        "sampled": len(picked),
        "skipped": skipped,
        "dataset": {
            "name": f"自动出题 {len(out_items)} 题",
            "description": "邻居窗口=同条目 ±%d 块；gold 锚块精确标注" % neighbors,
            "items": out_items,
        },
    }


# ── cross_entry：跨条目多跳模板出题（M2）──────────────────────────────


def _chunkRecords(items: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    """把条目输入展平成块记录（`knowledge_id#chunk_index` 为唯一块 id）。

    无 `knowledge_id` 的条目直接跳过：跨条目题必须能指回条目身份；
    空块不参与出题与语料冻结。
    """
    records: List[Dict[str, str]] = []
    seen = set()
    for it in items or []:
        kid = str(it.get("knowledge_id") or "").strip()
        if not kid:
            continue
        title = str(it.get("title") or "")
        content = str(it.get("content") or "")
        chunks = it.get("chunks") or []
        if not chunks:
            # 端点的 visible_items 只回 content（无 chunks）；整条当一个块，
            # 否则跨条目出题在真实端点上恒 0 可用条目。
            text = content.strip()
            if text:
                chunkId = f"{kid}#0"
                if chunkId not in seen:
                    seen.add(chunkId)
                    records.append({
                        "chunk_id": chunkId,
                        "entry_id": kid,
                        "title": title,
                        "text": text,
                    })
            continue
        for idx, chunk in enumerate(chunks):
            text = chunk.get("content") or content[
                chunk.get("char_start", 0): chunk.get("char_end", 0)
            ]
            text = str(text or "").strip()
            if not text:
                continue
            chunkId = f"{kid}#{idx}"
            if chunkId in seen:
                continue
            seen.add(chunkId)
            records.append({
                "chunk_id": chunkId,
                "entry_id": kid,
                "title": title,
                "text": text,
            })
    return records


def _extractFacts(records: Sequence[Dict[str, str]]) -> List[Dict[str, str]]:
    """从块文本确定性抽取 `主体-属性-客体`；抽不到就跳过（不猜事实）。"""
    facts: List[Dict[str, str]] = []
    seen = set()
    for record in records:
        for match in _FACT_PATTERN.finditer(record["text"]):
            subject = match.group("subject").strip()
            attribute = match.group("attribute").strip()
            value = match.group("value").strip()
            if not subject or not attribute or not value:
                continue
            key = (record["chunk_id"], subject, attribute, value)
            if key in seen:
                continue
            seen.add(key)
            facts.append({
                "subject": subject,
                "attribute": attribute,
                "value": value,
                "chunk_id": record["chunk_id"],
                "entry_id": record["entry_id"],
                "text": record["text"],
            })
    return facts


def _groupFacts(facts: Sequence[Dict[str, str]], field: str) -> Dict[str, List[Dict[str, str]]]:
    grouped: Dict[str, List[Dict[str, str]]] = {}
    for fact in facts:
        grouped.setdefault(str(fact[field]), []).append(fact)
    return grouped


def _joinNames(names: Sequence[str]) -> str:
    """中文并列：A、B和C（实体名加「」便于模板题识别）。"""
    quoted = [f"「{name}」" for name in names]
    if len(quoted) == 1:
        return quoted[0]
    return "、".join(quoted[:-1]) + "和" + quoted[-1]


def _isPersonAttribute(attribute: str) -> bool:
    return any(word in attribute for word in _PERSON_ATTRIBUTES)


def _isSelfContainedQuestion(query: str) -> bool:
    """脱离上下文可读：无代词/指示词、无模板占位、长度达标。

    只做确定性丢弃判定，不自动改写（改写留给显式注入的 LLM 润色路径）。
    """
    text = str(query or "").strip()
    if len(text) < _MIN_QUERY_CHARS:
        return False
    if "{" in text or "}" in text:
        return False
    return not any(word in text for word in _PRONOUN_WORDS)


def _crossEntryCandidates(facts: Sequence[Dict[str, str]]) -> List[Dict[str, Any]]:
    """生成三类跨条目候选：同主体多属性 / 实体接力链 / 同属性并列。

    每题固定 2–4 个支持块，且支持块必须落在 ≥2 个条目上——单条目题不属于
    本模式。候选按输入顺序确定性枚举，随机采样只发生在调用方 shuffle。
    """
    candidates: List[Dict[str, Any]] = []
    seen = set()

    def _add(kind: str, query: str, picked: Sequence[Dict[str, str]]) -> bool:
        support = list(dict.fromkeys(fact["chunk_id"] for fact in picked))
        if len(support) < 2:
            return False
        key = (query, tuple(sorted(support)))
        if key in seen:
            return False
        seen.add(key)
        candidates.append({
            "kind": kind,
            "query": query,
            "support_chunk_ids": support,
            "facts": list(picked),
        })
        return len(candidates) >= _MAX_CROSS_CANDIDATES

    bySubject = _groupFacts(facts, "subject")
    byAttribute = _groupFacts(facts, "attribute")

    # ① 同一主体在多个条目里的不同属性 → 问"分别是什么"
    for subject in sorted(bySubject):
        perEntry = _groupFacts(bySubject[subject], "entry_id")
        entries = sorted(perEntry)[:_MAX_CROSS_ENTRIES]
        for size in range(2, len(entries) + 1):
            for combo in itertools.combinations(entries, size):
                picked: List[Dict[str, str]] = []
                usedAttributes = set()
                for entry in combo:
                    choices = [
                        fact for fact in perEntry[entry]
                        if fact["attribute"] not in usedAttributes
                    ]
                    if not choices:
                        continue
                    picked.append(choices[0])
                    usedAttributes.add(choices[0]["attribute"])
                if len(picked) < 2 or len(usedAttributes) < 2:
                    continue
                attrText = "和".join(fact["attribute"] for fact in picked)
                if _add(
                    "converging_same_subject",
                    f"「{subject}」的{attrText}分别是什么？",
                    picked,
                ):
                    return candidates

    # ② 实体接力链：一条事实的客体是另一条事实的主体（跨条目）
    for first in facts:
        for second in bySubject.get(first["value"], []):
            if second["entry_id"] == first["entry_id"]:
                continue
            if (second["attribute"] == first["attribute"]
                    and second["value"] == first["value"]):
                continue
            if _add(
                "converging_chain",
                f"「{first['subject']}」的{first['attribute']}"
                f"对应的{second['attribute']}是什么？",
                [first, second],
            ):
                return candidates

    # ③ 同一属性在不同主体上的并列（跨条目、不同主体）
    for attribute in sorted(byAttribute):
        perEntry = _groupFacts(byAttribute[attribute], "entry_id")
        entries = sorted(perEntry)[:_MAX_CROSS_ENTRIES]
        for size in range(2, len(entries) + 1):
            for combo in itertools.combinations(entries, size):
                picked: List[Dict[str, str]] = []
                usedSubjects = set()
                for entry in combo:
                    choices = [
                        fact for fact in perEntry[entry]
                        if fact["subject"] not in usedSubjects
                    ]
                    if not choices:
                        continue
                    picked.append(choices[0])
                    usedSubjects.add(choices[0]["subject"])
                if len(picked) < 2:
                    continue
                names = [fact["subject"] for fact in picked]
                tail = "谁" if _isPersonAttribute(attribute) else "什么"
                if _add(
                    "parallel_property",
                    f"{_joinNames(names)}的{attribute}分别是{tail}？",
                    picked,
                ):
                    return candidates
    return candidates


def _pickDecoyChunks(
    candidate: Dict[str, Any], facts: Sequence[Dict[str, str]],
) -> List[str]:
    """为一道跨条目题挑 ≥2 条 hard negative（块 id，均来自真实语料）。

    三型诱饵（每型优先取一条，不足再回填）：
    - 同主体错日期/错值（块内有不同日期时按日期优先）；
    - 共享查询词但换主体（同属性、不同主体）；
    - 换主体近重复（同属性且同客体、不同主体）。
    同主体且同属性同客体的复述不算反向干扰；不足 2 条时题目丢弃并计数。
    """
    supportChunkIds = set(candidate["support_chunk_ids"])
    supportSubjects = {fact["subject"] for fact in candidate["facts"]}
    supportAttributes = {fact["attribute"] for fact in candidate["facts"]}
    supportValues = {fact["value"] for fact in candidate["facts"]}
    supportDates = set()
    for fact in candidate["facts"]:
        supportDates |= set(_DATE_PATTERN.findall(fact["text"]))

    sameEntity: List[str] = []
    sharedWords: List[str] = []
    nearDuplicate: List[str] = []
    for fact in facts:
        if fact["chunk_id"] in supportChunkIds:
            continue
        sameAttribute = fact["attribute"] in supportAttributes
        dates = set(_DATE_PATTERN.findall(fact["text"]))
        if fact["subject"] in supportSubjects:
            if sameAttribute and fact["value"] in supportValues:
                continue  # 同主体同值＝复述，不是反向干扰
            if dates and supportDates and not (dates & supportDates):
                sameEntity.insert(0, fact["chunk_id"])
            else:
                sameEntity.append(fact["chunk_id"])
        elif sameAttribute:
            sharedWords.append(fact["chunk_id"])
            if fact["value"] in supportValues:
                nearDuplicate.append(fact["chunk_id"])

    picked: List[str] = []
    for bucket in (sameEntity, sharedWords, nearDuplicate):
        for chunkId in bucket:
            if chunkId not in picked:
                picked.append(chunkId)
                break
    for bucket in (sameEntity, sharedWords, nearDuplicate):
        for chunkId in bucket:
            if len(picked) >= _MAX_DECOYS:
                return picked
            if chunkId not in picked:
                picked.append(chunkId)
    return picked[:_MAX_DECOYS]


def _polishCrossQuestion(
    llm_fn: Callable[[str], str], candidate: Dict[str, Any],
) -> str:
    """可选 LLM 润色：只改问法，不引入支持事实之外的信息。"""
    factsText = "\n".join(
        f"- {fact['subject']} 的 {fact['attribute']} 是 {fact['value']}"
        for fact in candidate["facts"]
    )
    prompt = CROSS_ENTRY_PROMPT_TEMPLATE.format(
        query=candidate["query"], facts=factsText
    )
    parsed = _extract_json(llm_fn(prompt) or "")
    return str((parsed or {}).get("question") or "").strip()


def _generateCrossEntryItems(
    items: Sequence[Dict[str, Any]],
    sample_n: int,
    llm_fn: Optional[Callable[[str], str]],
    rng_seed: Optional[int],
) -> Dict[str, Any]:
    """cross_entry 模板出题主体：≥2 可用条目才出题，丢弃题计数不假装全覆盖。"""
    records = _chunkRecords(items or [])
    facts = _extractFacts(records)
    usableEntries = sorted({fact["entry_id"] for fact in facts})
    discarded = {"not_self_contained": 0, "insufficient_decoys": 0}
    llmFallback = 0

    if len(usableEntries) < 2:
        return {
            "mode": CROSS_ENTRY_MODE,
            "error": (
                "跨条目出题至少需要 2 个可用条目（有知识 id 且能抽出 "
                "主体-属性-客体；当前 %d 个），拒绝降级为单条目题"
                % len(usableEntries)
            ),
            "generated": 0,
            "sampled": 0,
            "skipped": 0,
            "discarded": discarded,
            "llm_fallback": 0,
        }

    candidates = _crossEntryCandidates(facts)
    # 图臂自动种子：把抽取到的事实去重后带进 dataset，供 multihop_eval
    # 自动建 knowledge_facts；没有这一步，C 臂永远要求调用方手工给 fact id。
    graphTriples: List[Dict[str, str]] = []
    seenTriples = set()
    for fact in facts:
        key = (fact["subject"], fact["attribute"], fact["value"])
        if key in seenTriples:
            continue
        seenTriples.add(key)
        graphTriples.append({
            "subject": fact["subject"],
            "attribute": fact["attribute"],
            "value": fact["value"],
            "content": f"{fact['subject']} 的 {fact['attribute']} 是 {fact['value']}",
        })
    rng = random.Random(rng_seed)
    rng.shuffle(candidates)
    attempted = candidates[: max(0, int(sample_n))]

    outItems: List[Dict[str, Any]] = []
    for candidate in attempted:
        query = str(candidate["query"])
        if not _isSelfContainedQuestion(query):
            discarded["not_self_contained"] += 1
            continue
        decoyChunks = _pickDecoyChunks(candidate, facts)
        if len(decoyChunks) < 2:
            discarded["insufficient_decoys"] += 1
            continue
        if llm_fn is not None:
            try:
                polished = _polishCrossQuestion(llm_fn, candidate)
            except Exception as e:  # noqa: BLE001 - 润色失败保留模板题并计数
                logger.warning("跨条目题润色失败（保留模板题）: %s", e)
                polished = ""
            if polished and _isSelfContainedQuestion(polished):
                query = polished
            else:
                llmFallback += 1
        item = {
            "query": query,
            "support_chunk_ids": list(candidate["support_chunk_ids"]),
            "decoy_chunk_ids": decoyChunks,
            "category": MULTIHOP_CATEGORY,
            "source": CROSS_ENTRY_SOURCE,
        }
        if candidate["kind"] == "converging_chain":
            # 只有接力链题天然是两跳；图臂只吃这类，其他题型不硬塞
            item["support_fact_keys"] = [
                [fact["subject"], fact["attribute"], fact["value"]]
                for fact in candidate["facts"]
            ]
        outItems.append(item)

    return {
        "mode": CROSS_ENTRY_MODE,
        "generated": len(outItems),
        "sampled": len(attempted),
        "skipped": discarded["not_self_contained"] + discarded["insufficient_decoys"],
        "discarded": discarded,
        "llm_fallback": llmFallback,
        "dataset": {
            "name": f"跨条目多跳题 {len(outItems)} 题",
            "description": (
                "mode=cross_entry；support ≥2 块且跨 ≥2 条目，hard negative ≥2；"
                "模板路径不调用 LLM；机制读数，不代表产品准确率"
            ),
            "mode": CROSS_ENTRY_MODE,
            "corpus": [
                {
                    "chunk_id": record["chunk_id"],
                    "entry_id": record["entry_id"],
                    "title": record["title"],
                    "text": record["text"],
                }
                for record in records
            ],
            "graph_triples": graphTriples[:500],
            "items": outItems,
        },
    }
