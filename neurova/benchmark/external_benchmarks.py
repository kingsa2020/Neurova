# -*- coding: utf-8 -*-
"""外部记忆/检索基准适配器（HS-23）。

约束：
- **仅在本地手动运行**，外部语料数据不入库、不提交（`commit_allowed=False`）；
- 每个适配器显式登记许可状态：许可未核验的数据集默认拒绝加载（可用
  `allow_unverified_license=True` 显式确认后仅本地研究使用）；
- 输入路径在仓库工作树内一律拒绝（防止把外部语料/答案复制进仓库）；
- 归一化为统一形状：``rows``（role_id/content/metadata）+ ``cases``
  （case_id/question/gold_answer/category/evidence_roles），供本地确定性检索
  或可选独立 judge 复用；无付费模型调用。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]

#: 外部基准统一成本/边界口径（报告与适配器输出共用，单源）
LOCAL_ONLY_COST: Dict[str, Any] = {
    "mode": "local_manual",
    "paid_model": False,
    "network_required": False,
    "note": "外部基准仅本地手动运行；外部数据不入库/不提交；CI 不接付费模型",
}


class ExternalBenchmarkError(ValueError):
    """外部基准适配/许可/路径边界错误。"""


class ExternalDataInRepoError(ExternalBenchmarkError):
    """外部语料路径落在仓库工作树内（禁止外部数据入库）。"""


class LicenseNotVerifiedError(ExternalBenchmarkError):
    """许可未核验的数据集需要显式确认后才能本地加载。"""


def _assertOutsideRepo(path: Path) -> None:
    resolved = Path(path).resolve()
    try:
        resolved.relative_to(REPO_ROOT)
    except ValueError:
        return
    raise ExternalDataInRepoError(
        f"外部基准数据不得位于仓库工作树内（不提交外部语料）: {resolved}"
    )


def _requireText(entry: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = entry.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


class ExternalBenchmarkAdapter:
    """外部基准适配器公共接口（许可/本地边界/统一归一化元数据）。"""

    name: str = ""
    displayName: str = ""
    license: str = "UNVERIFIED"
    licenseStatus: str = "unverified"
    usage: str = "local_research_only"
    requiresLicenseReview: bool = True
    localOnly: bool = True
    commitAllowed: bool = False

    def metadata(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.displayName or self.name,
            "license": self.license,
            "license_status": self.licenseStatus,
            "usage": self.usage,
            "requires_license_review": self.requiresLicenseReview,
            "local_only": True,
            "commit_allowed": False,
            "cost": dict(LOCAL_ONLY_COST),
        }

    def normalize(self, payload: Any) -> Dict[str, Any]:
        core = self._normalizePayload(payload)
        rows = core.get("rows")
        cases = core.get("cases")
        if not isinstance(rows, list) or not isinstance(cases, list) or not cases:
            raise ExternalBenchmarkError(
                f"{self.name} 归一化结果必须含非空 rows/cases"
            )
        return {
            "benchmark": self.name,
            "rows": rows,
            "cases": cases,
            "license": self.license,
            "license_status": self.licenseStatus,
            "usage": self.usage,
            "local_only": True,
            "commit_allowed": False,
            "cost": dict(LOCAL_ONLY_COST),
        }

    def load(
        self, path: str | Path, *, allowUnverifiedLicense: bool = False,
    ) -> Dict[str, Any]:
        source = Path(path)
        _assertOutsideRepo(source)
        if not source.is_file():
            raise ExternalBenchmarkError(f"外部基准数据文件不存在: {source}")
        if self.requiresLicenseReview and not allowUnverifiedLicense:
            raise LicenseNotVerifiedError(
                f"{self.name} 的许可状态为 {self.licenseStatus}（{self.license}），"
                "需显式 allow_unverified_license=True 确认仅本地研究使用"
            )
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ExternalBenchmarkError(f"外部基准数据解析失败: {exc}") from exc
        result = self.normalize(raw)
        result["source_name"] = source.name
        return result

    def _normalizePayload(self, payload: Any) -> Dict[str, Any]:
        raise NotImplementedError


class LongMemEvalAdapter(ExternalBenchmarkAdapter):
    """LongMemEval 适配器（MIT；显式登记许可；本地手动）。"""

    name = "longmemeval"
    displayName = "LongMemEval"
    license = "MIT"
    licenseStatus = "verified"
    usage = "local_manual_research"
    requiresLicenseReview = False

    def _normalizePayload(self, payload: Any) -> Dict[str, Any]:
        if isinstance(payload, Mapping) and "questions" in payload:
            entries = payload.get("questions")
        elif isinstance(payload, list):
            entries = payload
        else:
            raise ExternalBenchmarkError("LongMemEval 输入须为问题列表或 {questions:[...]}")
        rows: List[Dict[str, Any]] = []
        cases: List[Dict[str, Any]] = []
        for index, entry in enumerate(entries or []):
            if not isinstance(entry, Mapping):
                raise ExternalBenchmarkError(f"LongMemEval 第 {index} 条问题不是对象")
            qid = _requireText(entry, "question_id", "id") or f"q{index}"
            question = _requireText(entry, "question")
            if not question:
                raise ExternalBenchmarkError(f"LongMemEval 问题 {qid} 缺少 question")
            answer = _requireText(entry, "answer")
            sessions = entry.get("haystack_sessions") or entry.get("sessions") or []
            sessionIds = entry.get("haystack_session_ids") or entry.get("session_ids") or []
            evidenceIds = {
                str(item) for item in (entry.get("evidence_session_ids") or entry.get("haystack_session_ids") or [])
                if str(item).strip()
            } if entry.get("evidence_session_ids") is not None else set()
            evidenceRoles: List[str] = []
            for sIndex, session in enumerate(sessions):
                sessionId = (
                    str(sessionIds[sIndex]) if sIndex < len(sessionIds)
                    else str(session.get("session_id") if isinstance(session, Mapping) else "") or f"s{sIndex}"
                )
                if isinstance(session, Mapping):
                    messages = session.get("messages") or session.get("turns") or session.get("events") or []
                else:
                    messages = session if isinstance(session, list) else []
                for mIndex, message in enumerate(messages):
                    if isinstance(message, Mapping):
                        content = _requireText(message, "content", "text", "message")
                    else:
                        content = str(message).strip()
                    if not content:
                        continue
                    roleId = f"lme:{qid}:{sessionId}:{mIndex}"
                    rows.append({
                        "role_id": roleId,
                        "content": content,
                        "metadata": {
                            "benchmark": self.name, "question_id": qid, "session_id": sessionId,
                        },
                    })
                    if sessionId in evidenceIds:
                        evidenceRoles.append(roleId)
            cases.append({
                "case_id": f"lme:{qid}",
                "question": question,
                "gold_answer": answer,
                "category": _requireText(entry, "question_type", "category") or "longmemeval",
                "evidence_roles": evidenceRoles,
            })
        if not cases:
            raise ExternalBenchmarkError("LongMemEval 输入没有可用 case")
        return {"rows": rows, "cases": cases}


class LoCoMoAdapter(ExternalBenchmarkAdapter):
    """LoCoMo 适配器（许可待另核；默认拒绝加载，显式确认后仅本地研究）。"""

    name = "locomo"
    displayName = "LoCoMo"
    license = "UNVERIFIED"
    licenseStatus = "unverified"
    usage = "local_research_only"
    requiresLicenseReview = True

    def _normalizePayload(self, payload: Any) -> Dict[str, Any]:
        if isinstance(payload, Mapping) and "conversations" in payload:
            entries = payload.get("conversations")
        elif isinstance(payload, list):
            entries = payload
        elif isinstance(payload, Mapping):
            entries = [payload]
        else:
            raise ExternalBenchmarkError("LoCoMo 输入须为对话对象或列表")
        rows: List[Dict[str, Any]] = []
        cases: List[Dict[str, Any]] = []
        for cIndex, entry in enumerate(entries or []):
            if not isinstance(entry, Mapping):
                raise ExternalBenchmarkError(f"LoCoMo 第 {cIndex} 条对话不是对象")
            sampleId = _requireText(entry, "sample_id", "id", "conversation_id") or f"c{cIndex}"
            conversation = entry.get("conversation") or entry.get("sessions") or {}
            diaToRole: Dict[str, str] = {}
            if isinstance(conversation, Mapping):
                sessionItems = list(conversation.items())
            elif isinstance(conversation, list):
                sessionItems = [(f"s{idx}", item) for idx, item in enumerate(conversation)]
            else:
                sessionItems = []
            for sessionKey, turns in sessionItems:
                if not isinstance(turns, list):
                    continue
                for tIndex, turn in enumerate(turns):
                    if not isinstance(turn, Mapping):
                        continue
                    text = _requireText(turn, "text", "content", "message")
                    if not text:
                        continue
                    speaker = _requireText(turn, "speaker", "role")
                    diaId = _requireText(turn, "dia_id", "id") or f"{sessionKey}:{tIndex}"
                    roleId = f"locomo:{sampleId}:{diaId}"
                    diaToRole[str(diaId)] = roleId
                    rows.append({
                        "role_id": roleId,
                        "content": f"{speaker}: {text}" if speaker else text,
                        "metadata": {
                            "benchmark": self.name, "sample_id": sampleId, "session": str(sessionKey),
                            "dia_id": str(diaId), "speaker": speaker,
                        },
                    })
            qaEntries = entry.get("qa") or entry.get("questions") or []
            for qIndex, qa in enumerate(qaEntries):
                if not isinstance(qa, Mapping):
                    continue
                question = _requireText(qa, "question", "query")
                if not question:
                    continue
                evidence = qa.get("evidence") or qa.get("evidence_ids") or []
                if isinstance(evidence, str):
                    evidence = [evidence]
                evidenceRoles = [
                    diaToRole[str(dia)] for dia in evidence if str(dia) in diaToRole
                ]
                cases.append({
                    "case_id": f"locomo:{sampleId}:q{qIndex}",
                    "question": question,
                    "gold_answer": _requireText(qa, "answer", "gold_answer"),
                    "category": _requireText(qa, "category") or "locomo",
                    "evidence_roles": evidenceRoles,
                })
        if not cases:
            raise ExternalBenchmarkError("LoCoMo 输入没有可用 case")
        return {"rows": rows, "cases": cases}


class BeirSciFactAdapter(ExternalBenchmarkAdapter):
    """BEIR SciFact 适配器（仅本地研究；许可按数据来源另核）。"""

    name = "beir_scifact"
    displayName = "BEIR SciFact"
    license = "UNVERIFIED"
    licenseStatus = "unverified"
    usage = "local_research_only"
    requiresLicenseReview = True

    def _normalizePayload(self, payload: Any) -> Dict[str, Any]:
        if not isinstance(payload, Mapping):
            raise ExternalBenchmarkError("BEIR SciFact 输入须为 {corpus, queries, qrels}")
        corpus = payload.get("corpus") or []
        queries = payload.get("queries") or []
        qrels = payload.get("qrels") or {}
        rows: List[Dict[str, Any]] = []
        for index, doc in enumerate(corpus):
            if not isinstance(doc, Mapping):
                raise ExternalBenchmarkError(f"BEIR corpus 第 {index} 条不是对象")
            docId = _requireText(doc, "_id", "id", "doc_id") or f"doc{index}"
            title = _requireText(doc, "title")
            text = _requireText(doc, "text", "body")
            content = f"{title}\n{text}".strip() if title and text else (text or title)
            if not content:
                continue
            rows.append({
                "role_id": f"scifact:{docId}",
                "content": content,
                "metadata": {"benchmark": self.name, "doc_id": docId},
            })
        cases: List[Dict[str, Any]] = []
        for index, query in enumerate(queries):
            if not isinstance(query, Mapping):
                raise ExternalBenchmarkError(f"BEIR queries 第 {index} 条不是对象")
            qid = _requireText(query, "_id", "id", "query_id") or f"q{index}"
            text = _requireText(query, "text", "query")
            if not text:
                continue
            relevant = qrels.get(qid) if isinstance(qrels, Mapping) else None
            if isinstance(relevant, Mapping):
                relevantIds = [str(k) for k, v in relevant.items() if float(v or 0) > 0]
            elif isinstance(relevant, list):
                relevantIds = [str(item) for item in relevant]
            else:
                relevantIds = []
            cases.append({
                "case_id": f"scifact:{qid}",
                "question": text,
                "gold_answer": "",
                "category": "beir_scifact",
                "evidence_roles": [f"scifact:{docId}" for docId in relevantIds],
            })
        if not cases:
            raise ExternalBenchmarkError("BEIR SciFact 输入没有可用 query")
        return {"rows": rows, "cases": cases}


_ADAPTERS: Dict[str, ExternalBenchmarkAdapter] = {
    adapter.name: adapter
    for adapter in (
        LongMemEvalAdapter(),
        LoCoMoAdapter(),
        BeirSciFactAdapter(),
    )
}

_ADAPTER_ALIASES = {
    "longmemeval": "longmemeval",
    "long_mem_eval": "longmemeval",
    "locomo": "locomo",
    "beir_scifact": "beir_scifact",
    "beir-scifact": "beir_scifact",
    "scifact": "beir_scifact",
}


def listExternalBenchmarks() -> List[Dict[str, Any]]:
    """列出全部外部基准适配器元数据（许可/本地边界/成本口径）。"""
    return [adapter.metadata() for adapter in _ADAPTERS.values()]


def getExternalBenchmarkAdapter(name: str) -> ExternalBenchmarkAdapter:
    key = str(name or "").strip().lower().replace(" ", "_")
    canonical = _ADAPTER_ALIASES.get(key)
    if not canonical:
        raise ExternalBenchmarkError(f"未知外部基准适配器: {name!r}")
    return _ADAPTERS[canonical]