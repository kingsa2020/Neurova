# -*- coding: utf-8 -*-
"""M5-lite：跨文档合成候选（证据约束 + 人工审阅 + 默认关）。

前置读数（2026-12-10，24 条目/80 题）：知识库检索 hit@5=0.875，但
support_coverage=0.362、trap_fail=25/80——检索能碰到一条，但不足以合成答案。

本卡只做受控试点，不是全量生产：
- **默认关**：``NEUROVA_CROSSDOC_SYNTHESIS`` 未开时 CLI/扫描直通；
- 离线把跨条目题交给 LLM，只允许用 support 事实作答；
- 逐条校验 ``used_chunk_ids ⊆ support``、``quotes`` 必须是原文子串、
  答案无指代词；敏感内容复用 S7 准入筛查；
- 候选先落 JSONL 账本（pending），人工 approve 后才写知识条目；
- **不直写 knowledge_facts**、不自动转正。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from neurova.core.data_root import get_data_root
from neurova.core.logger import get_logger

logger = get_logger(__name__)

SYNTHESIS_ENV = "NEUROVA_CROSSDOC_SYNTHESIS"
DEFAULT_MAX_CANDIDATES = 20
MIN_ANSWER_CHARS = 8
MAX_ANSWER_CHARS = 500
MAX_QUOTES = 6
STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"

#: 指代/指示词（合成答案必须自包含；M5 读侧校验）
_DEICTIC_TERMS = (
    "他", "她", "它", "这个", "那个", "上述", "前者", "后者", "这里", "那里",
)

_SYNTH_PROMPT = (
    "你是知识合成器。只使用下面的支持事实回答用户问题，不得引入事实外信息。\n"
    "要求：答案自包含、不得使用代词/指示词；长度 {min}–{max} 字。\n"
    '只输出 JSON：{{"answer":"……","used_chunk_ids":["……"],"quotes":["……"]}}；'
    "quotes 必须是支持事实里的原文片段，不得改写。\n"
    "问题：{question}\n支持事实：\n{facts}"
)


def synthesisEnabled() -> bool:
    """M5-lite 门控：默认 off；显式 1/true/yes/on 才开。"""
    raw = (os.environ.get(SYNTHESIS_ENV) or "off").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _normalize(text: Any) -> str:
    return " ".join(str(text or "").split())


def _parseJsonObject(text: str) -> Optional[Dict[str, Any]]:
    """从 LLM 输出解析首个 JSON 对象（剥代码围栏）；畸形返回 None。"""
    cleaned = re.sub(r"```(?:json)?|```", "", text or "")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(cleaned[start : end + 1])
    except Exception as exc:  # noqa: BLE001 - LLM 输出不可信，但畸形原文要留痕
        logger.warning("跨文档合成 JSON 解析失败: %s: %s", type(exc).__name__, exc)
        return None
    return value if isinstance(value, dict) else None


def _hasDeictic(text: str) -> bool:
    return any(term in (text or "") for term in _DEICTIC_TERMS)


def _reject(reason: str) -> Dict[str, Any]:
    return {"status": "rejected", "reason": reason}


def synthesizeCandidate(
    question: str,
    supportChunks: Sequence[Dict[str, str]],
    llmFn: Callable[[str], str],
) -> Dict[str, Any]:
    """单题合成 + 证据校验；失败返回 ``{"status":"rejected","reason":...}``。

    supportChunks：``[{"chunk_id": str, "text": str}]``，至少 2 条。
    """
    support = [
        {"chunk_id": str(c.get("chunk_id") or ""), "text": _normalize(c.get("text"))}
        for c in supportChunks or []
        if str(c.get("chunk_id") or "") and _normalize(c.get("text"))
    ]
    if len(support) < 2:
        return _reject("support 不足 2 条")
    supportIds = [c["chunk_id"] for c in support]
    factsText = "\n".join(f"- [{c['chunk_id']}] {c['text']}" for c in support)
    prompt = _SYNTH_PROMPT.format(
        min=MIN_ANSWER_CHARS, max=MAX_ANSWER_CHARS,
        question=str(question or "").strip(), facts=factsText,
    )
    try:
        raw = llmFn(prompt)
    except Exception as exc:  # noqa: BLE001 - 合成失败不落候选
        return _reject(f"LLM 失败: {exc}")
    parsed = _parseJsonObject(str(raw or ""))
    if not parsed:
        logger.warning("crossdoc 合成输出不是 JSON: %r", str(raw or "")[:300])
        return _reject("LLM 输出不是 JSON 对象")
    answer = str(parsed.get("answer") or "").strip()
    usedRaw = parsed.get("used_chunk_ids") or []
    quotesRaw = parsed.get("quotes") or []
    if not isinstance(usedRaw, list) or not isinstance(quotesRaw, list):
        return _reject("used_chunk_ids/quotes 必须是数组")
    usedIds = [str(item) for item in usedRaw if str(item)]
    quotes = [_normalize(item) for item in quotesRaw if _normalize(item)][:MAX_QUOTES]
    if not answer or len(answer) < MIN_ANSWER_CHARS or len(answer) > MAX_ANSWER_CHARS:
        return _reject("答案为空或长度越界")
    if _hasDeictic(answer):
        return _reject("答案含指代词")
    if not usedIds or any(item not in supportIds for item in usedIds):
        return _reject("used_chunk_ids 不是 support 子集")
    if not quotes:
        return _reject("缺 quotes 证据")
    supportTexts = [c["text"] for c in support]
    if any(not any(quote in text for text in supportTexts) for quote in quotes):
        return _reject("quote 不是支持事实原文")
    try:
        from neurova.memory_admission import screenMemoryContent

        if screenMemoryContent(answer) is not None:
            return _reject("敏感内容，禁止写入")
    except Exception:  # noqa: BLE001 - 准入筛查失败按拒绝处理
        return _reject("准入筛查失败")
    return {
        "status": "ok",
        "question": str(question or "").strip(),
        "answer": answer,
        "support_chunk_ids": supportIds,
        "used_chunk_ids": usedIds,
        "quotes": quotes,
    }


def synthesizeCandidates(
    dataset: Dict[str, Any],
    llmFn: Callable[[str], str],
    maxCandidates: int = DEFAULT_MAX_CANDIDATES,
) -> Dict[str, Any]:
    """对 cross_entry dataset 逐题合成；返回候选/拒绝/尝试计数。"""
    corpus = {
        str(row.get("chunk_id") or ""): str(row.get("text") or "")
        for row in (dataset.get("corpus") or [])
        if str(row.get("chunk_id") or "")
    }
    items = list(dataset.get("items") or [])[: max(0, int(maxCandidates))]
    candidates: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    for item in items:
        supportIds = [str(cid) for cid in (item.get("support_chunk_ids") or [])]
        support = [
            {"chunk_id": cid, "text": corpus.get(cid, "")}
            for cid in supportIds
            if corpus.get(cid)
        ]
        result = synthesizeCandidate(str(item.get("query") or ""), support, llmFn)
        if result.get("status") == "ok":
            result["source"] = "crossdoc_synthesis"
            candidates.append(result)
        else:
            rejected.append({
                "question": str(item.get("query") or ""),
                "reason": result.get("reason", ""),
                "support_chunk_ids": supportIds,
            })
    return {
        "attempted": len(items),
        "candidates": candidates,
        "rejected": rejected,
    }


class CrossDocCandidateStore:
    """JSONL 候选账本（pending → approved/rejected）；写前 tmp+replace。"""

    def __init__(self, path: Optional[Path] = None):
        self._path = Path(path) if path is not None else (
            Path(get_data_root()) / "knowledge" / "crossdoc_candidates.jsonl"
        )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    @property
    def path(self) -> Path:
        return self._path

    def _read(self) -> List[Dict[str, Any]]:
        if not self._path.exists():
            return []
        rows: List[Dict[str, Any]] = []
        for line in self._path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:  # noqa: BLE001 - 坏行跳过并留痕
                logger.warning("crossdoc 候选账本坏行已跳过")
                continue
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def _write(self, rows: Sequence[Dict[str, Any]]) -> None:
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self._path)

    def list(
        self,
        status: Optional[str] = None,
        *,
        agentId: Optional[str] = None,
        tenantId: Optional[str] = None,
        ownerUserId: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._read()
        out = []
        for row in rows:
            if status and row.get("status") != status:
                continue
            if agentId is not None and row.get("agent_id") != agentId:
                continue
            if tenantId is not None and row.get("tenant_id") != tenantId:
                continue
            if ownerUserId is not None and row.get("owner_user_id") != ownerUserId:
                continue
            out.append(row)
        return out

    def get(self, candidateId: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for row in self._read():
                if row.get("candidate_id") == candidateId:
                    return row
        return None

    @staticmethod
    def _candidateId(question: str, agentId: str, tenantId: str, ownerUserId: str) -> str:
        raw = f"{agentId}\x1f{tenantId}\x1f{ownerUserId}\x1f{question}"
        return "cd_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def propose(
        self,
        *,
        question: str,
        answer: str,
        support_chunk_ids: Sequence[str],
        used_chunk_ids: Sequence[str],
        quotes: Sequence[str],
        agent_id: str,
        tenant_id: str,
        owner_user_id: str,
    ) -> Dict[str, Any]:
        question = str(question or "").strip()
        answer = str(answer or "").strip()
        if not question or not answer:
            raise ValueError("question/answer 不能为空")
        candidateId = self._candidateId(question, agent_id, tenant_id, owner_user_id)
        with self._lock:
            rows = self._read()
            for row in rows:
                if row.get("candidate_id") == candidateId:
                    return dict(row)  # 幂等：同作用域同题只留一条
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            row = {
                "candidate_id": candidateId,
                "status": STATUS_PENDING,
                "question": question,
                "answer": answer,
                "support_chunk_ids": list(support_chunk_ids),
                "used_chunk_ids": list(used_chunk_ids),
                "quotes": list(quotes),
                "source": "crossdoc_synthesis",
                "agent_id": str(agent_id),
                "tenant_id": str(tenant_id),
                "owner_user_id": str(owner_user_id),
                "created_at": now,
                "decided_at": "",
                "decided_by": "",
                "reason": "",
                "knowledge_id": "",
            }
            rows.append(row)
            self._write(rows)
            return dict(row)

    def approve(
        self,
        candidateId: str,
        repo: Any,
        *,
        agentId: str,
        tenantId: str,
        userName: str,
    ) -> Dict[str, Any]:
        with self._lock:
            rows = self._read()
            target = next(
                (row for row in rows if row.get("candidate_id") == candidateId), None
            )
            if target is None:
                raise LookupError(f"候选不存在: {candidateId}")
            if target.get("status") != STATUS_PENDING:
                raise ValueError(f"候选已裁决: {target.get('status')}")
            if (
                target.get("agent_id") != agentId
                or target.get("tenant_id") != tenantId
            ):
                raise ValueError("候选作用域不匹配（拒绝跨 agent/租户审批）")
            questionText = str(target.get("question") or "").strip()
            answerText = str(target.get("answer") or "").strip()
            item = repo.create_knowledge(
                agent_id=agentId,
                title=questionText[:120],
                # 题面必须进正文：知识检索索引的是 content/chunk，title 不保证参与；
                # 只写答案会让合成条目“审批通过但检索不到自己的问题”（2026-12-10 实测）。
                content="问题：" + questionText + "\n答案：" + answerText,
                category="derived",
                tags=["crossdoc_synthesis"],
                source=f"crossdoc:{candidateId}",
                source_type="crossdoc_synthesis",
                owner_user_id=str(target.get("owner_user_id") or ""),
                tenant_id=tenantId,
                visibility="private",
                dedupe=True,
            )
            target["status"] = STATUS_APPROVED
            target["knowledge_id"] = str((item or {}).get("knowledge_id") or "")
            target["decided_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            target["decided_by"] = str(userName or "")
            self._write(rows)
            return dict(target)

    def reject(self, candidateId: str, *, reason: str, decided_by: str) -> Dict[str, Any]:
        with self._lock:
            rows = self._read()
            target = next(
                (row for row in rows if row.get("candidate_id") == candidateId), None
            )
            if target is None:
                raise LookupError(f"候选不存在: {candidateId}")
            if target.get("status") != STATUS_PENDING:
                raise ValueError(f"候选已裁决: {target.get('status')}")
            target["status"] = STATUS_REJECTED
            target["reason"] = str(reason or "")
            target["decided_by"] = str(decided_by or "")
            target["decided_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._write(rows)
            return dict(target)
