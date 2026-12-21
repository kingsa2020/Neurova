# -*- coding: utf-8 -*-
"""默认关能力读数面（升级计划 §15.1「观测与开关」欠的服务端面）。

只做一件事：把 §13.1 那九项开关的**现值**一次报清楚，让前端的开关面板不再抄一张
静态表。九项的名册与解点在 `neurova.knowledge.defaultOffFlags`，本模块不读环境变量、
不解释语义，也不提供任何写入：

- 默认关是产品/成本/安全决定（§6「不打包全开」），不是断点；本页的职责是**可观测**，
  不是把开闸做成一个按钮；
- 因此本面只报开关态与归属模块，不回传任何环境变量的实际内容（判据⑤钉这一条）。

治理门：管理员可读，非管理员 403，未登录 401——服务器开关态不是公开面。
独立叶子：端点逻辑不塞 knowledge_ontology.py（尺寸纪律），挂载走 `knowledge.py` 聚合器。
"""

from __future__ import annotations

from typing import Any, Dict, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.auth import get_current_user_or_service
from neurova.core.tenant_scope import resolve_tenant

router = APIRouter()


def _tenantOf(current_user: Dict[str, Any]) -> str:
    """操作者租户：探针读面的分区键（缺省 default）。"""
    return resolve_tenant(current_user)


@router.get("/observability/default-off")
async def getDefaultOffReadings(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """九项默认关开关的现值形读数（登录且管理员）。"""
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=403, detail="默认关能力态是服务器配置面，仅管理员可读")

    from neurova.knowledge.defaultOffFlags import defaultOffReadings

    return {"code": 0, "message": "success", "data": {"items": defaultOffReadings()}}


def _cqRowsForReadout(*, with_accuracy: Any = False, agent_id: Any = "default",
                      tenant_id: Any = "default"):
    """CQ 名册；`with_accuracy=true` 时合并规则可推导 CQ 的自动 oracle 读数。

    FastAPI 直接调用（测试）时 query 默认值是 `Query` 对象，不是 bool——
    非 bool 一律按关闭处理，避免测试/内部调用误触全局事实库。
    """
    from neurova.knowledge.ontology.cq_matrix import (
        cqTraceRows,
        cqTraceRowsWithAccuracy,
    )

    if not isinstance(with_accuracy, bool) or not with_accuracy:
        return cqTraceRows()
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine

    store = get_knowledge_fact_store()
    engine = ForwardChainingEngine(store)
    agent = agent_id if isinstance(agent_id, str) else "default"
    tenant = tenant_id if isinstance(tenant_id, str) else "default"
    return cqTraceRowsWithAccuracy(store, engine, agentId=agent, tenantId=tenant)


@router.get("/ontology/inference-ledger")
async def getInferenceLedger(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
    limit: int = Query(50, ge=1, le=200),
):
    """U6/MIE 推理账本只读面（admin）：报告可回放/审计。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.inference_ledger import InferenceLedger
    import neurova.knowledge.foundation as foundation

    store = foundation.get_knowledge_fact_store()
    agent = agent_id if isinstance(agent_id, str) else "default"
    rows = InferenceLedger(store).list(
        tenantId=resolve_tenant(current_user),
        agentId=agent,
        limit=int(limit) if isinstance(limit, int) else 50,
    )
    return {"code": 0, "message": "success", "data": {"items": rows}}


class InferenceReplayRequest(BaseModel):
    """反事实报告回放：按当前事实重算必要前提，只读。"""

    agent_id: str = "default"
    limit: int = Field(default=20, ge=1, le=200)
    # goalKey "subject|predicate|object" → 人工标注的前提 fact_id 列表；
    # 给了才计算 P/R/F1，没给整块 unevidenced。
    annotated: Dict[str, List[str]] = Field(default_factory=dict)


@router.post("/ontology/inference-ledger/replay")
def replayInferenceLedger(
    body: InferenceReplayRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """V14 账本回放（admin）：重算反事实报告并报稳定/漂移。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.inference_ledger import InferenceLedger
    import neurova.knowledge.foundation as foundation

    report = InferenceLedger(foundation.get_knowledge_fact_store()).replayCounterfact(
        tenantId=resolve_tenant(current_user),
        agentId=str(body.agent_id or ""),
        limit=int(body.limit),
        annotatedByGoal=dict(body.annotated or {}),
    )
    return {"code": 0, "message": "success", "data": report}


@router.get("/ontology/cq-matrix/simulated")
def getSimulatedCqMatrix(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """25-CQ 模拟域矩阵（admin）：临时库跑 fixture，绝不回写生产矩阵。"""
    if str((current_user or {}).get("role") or "") != "admin":
        raise HTTPException(status_code=403, detail="模拟 CQ 矩阵仅管理员可读")
    import os
    import shutil
    import tempfile

    from neurova.benchmark.cq_simulated_sources import (
        buildSimulatedAllCqs,
        simulatedCqMatrixRows,
    )
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    root = tempfile.mkdtemp(prefix="neurova_cq_sim_")
    store = None
    try:
        store = KnowledgeFactStore(os.path.join(root, "sim.db"))
        context = buildSimulatedAllCqs(store)
        report = simulatedCqMatrixRows(store, context)
    finally:
        if store is not None:
            store.close()
        shutil.rmtree(root, ignore_errors=True)
    return {
        "code": 0,
        "message": "success",
        "data": {
            "simulated": True,
            "source": report["source"],
            "caseCount": report["caseCount"],
            "passed": report["passed"],
            "items": report["rows"],
        },
    }


@router.get("/ontology/cq-matrix")
async def getCqMatrix(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    with_accuracy: bool = Query(False),
    agent_id: str = Query("default"),
):
    """CQ 追溯现值读数（登录可读）：元数据照 specs 票面，status 为探针现值。

    与 default-off 不同门：能力现值不是服务器配置面（探针只查产品面符号，
    不读任何开关），本体的 CQ 目录对全部登录使用者可见——知识使用者/审计员
    也是票面里的角色。名册与探针在 `neurova/knowledge/ontology/cq_matrix.py`。
    `with_accuracy=true` 时对规则可推导子集跑独立 oracle；默认关，避免每次
    页面加载都读全局事实库。
    """
    tenant = str((current_user or {}).get("tenant_id") or "default")
    return {
        "code": 0,
        "message": "success",
        "data": {
            "items": _cqRowsForReadout(
                with_accuracy=with_accuracy, agent_id=agent_id, tenant_id=tenant
            )
        },
    }


def _prototypeQueuePath() -> str:
    from neurova.core.data_root import dataPath

    return dataPath("ontology", "prototype_candidates.jsonl")


def _requireAdmin(current_user: Dict[str, Any]) -> None:
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=403, detail="候选审批是本体写面，仅管理员")


@router.get("/ontology/prototype-candidates")
async def listPrototypeCandidates(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    status: str = Query(""),
):
    """O5 候选队列读数（admin）：auto_promoted/pending/approved/rejected。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.prototype_queue import loadQueue

    rows = loadQueue(_prototypeQueuePath())
    wanted = status if isinstance(status, str) else ""
    if wanted:
        rows = [row for row in rows if str(row.get("status") or "") == wanted]
    return {"code": 0, "message": "success",
            "data": {"items": rows, "count": len(rows)}}


@router.post("/ontology/prototype-candidates/{candidate_id}/approve")
async def approvePrototypeCandidate(
    candidate_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    kind: str = Query("concept"),
    evidence_mode: str = "shadow",
):
    """显式审批候选 → 写 ontology 术语（admin；AJ-3 evidence_mode 默认 shadow）。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.prototype_queue import approveQueuedCandidate
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    try:
        receipt = approveQueuedCandidate(
            OntologyTermRegistry(get_knowledge_fact_store()),
            _prototypeQueuePath(),
            candidate_id,
            approvedBy=str(current_user.get("username") or current_user.get("user_id") or ""),
            kind=kind if isinstance(kind, str) and kind else "concept",
            evidenceMode=str(evidence_mode or "shadow"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "message": "success", "data": receipt}


@router.post("/ontology/prototype-candidates/{candidate_id}/reject")
async def rejectPrototypeCandidate(
    candidate_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """显式拒绝候选：只改队列，不写 ontology（admin）。"""
    _requireAdmin(current_user)
    from neurova.knowledge.ontology.prototype_queue import rejectQueuedCandidate

    receipt = rejectQueuedCandidate(
        _prototypeQueuePath(),
        candidate_id,
        rejectedBy=str(current_user.get("username") or current_user.get("user_id") or ""),
    )
    return {"code": 0, "message": "success", "data": receipt}


@router.get("/ontology/prototype-usage")
async def getPrototypeUsage(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """O5 已批准原型引用面（admin）：主体类型/谓词/客体/规则头计数。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.prototype_queue import approvedPrototypeUsage

    rows = approvedPrototypeUsage(
        get_knowledge_fact_store(), _prototypeQueuePath(),
        tenantId=resolve_tenant(current_user),
    )
    return {"code": 0, "message": "success",
            "data": {"items": rows, "count": len(rows)}}


@router.post("/ontology/label-codebook/run")
async def runLabelCodebook(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    k: int = Query(8, ge=2, le=32),
):
    """O5 候选生成操作化（admin）：本体标签→码本→候选→队列。"""
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.label_codebook import buildLabelPrototypes

    report = buildLabelPrototypes(
        get_knowledge_fact_store(),
        k=int(k) if isinstance(k, int) else 8,
        path=_prototypeQueuePath(),
    )
    return {"code": 0, "message": "success", "data": report}


class MaskedReasoningRequest(BaseModel):
    ratio: float = Field(default=0.5, ge=0.01, le=1.0)
    limit: int = Field(default=20, ge=1, le=100)
    agent_id: str = "default"
    # U6：默认对首个掩码 case 做必要前提归因；显式 goal/premise 可覆盖。
    attribute: bool = True
    goal_subject: str = ""
    goal_predicate: str = ""
    goal_object: str = ""
    premise_ids: List[str] = Field(default_factory=list)
    annotated_premise_ids: List[str] = Field(default_factory=list)
    # 迭代推理：每个目标形如 "subject|predicate|object"，走 proveGoal 确定性重试。
    iterate_goals: List[str] = Field(default_factory=list)
    iterate_budget: int = Field(default=3, ge=1, le=10)
    # 推理报告落账默认关；admin 显式开启才写 inference_ledger（不写事实）。
    record_ledger: bool = False


@router.post("/ontology/masked-reasoning")
async def runMaskedReasoningShadow(
    body: MaskedReasoningRequest,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """MIE-P1 shadow 读面（admin）：在真实事实上跑掩码补全，只读返回报告。

    手动触发、不接聊天主链、不改回答；`maskAndComplete` 只走 FactExclusion
    读侧排除，报告里的 `readonly.written` 必须为 false。样本先截 limit 再按
    ratio 选掩码，避免全库重算。

    U6 接线：`attribute`（默认开）对首个掩码 case 或显式 goal 跑
    `necessaryPremises` 反事实归因；`iterate_goals` 非空时跑
    `iterateInference` 确定性迭代；`record_ledger=true` 才把报告落
    `inference_ledger`（只追加报告，不改事实）。
    """
    _requireAdmin(current_user)
    from neurova.benchmark.masked_reasoning import (
        iterateInference,
        maskAndComplete,
        necessaryPremises,
        selectMaskedFacts,
    )
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.backward_chaining import proveGoal
    from neurova.knowledge.ontology.inference_ledger import InferenceLedger

    store = get_knowledge_fact_store()
    agent = body.agent_id if isinstance(body.agent_id, str) and body.agent_id else "default"
    tenant = resolve_tenant(current_user)
    limit = int(body.limit) if isinstance(body.limit, int) else 20
    ratio = float(body.ratio) if isinstance(body.ratio, (int, float)) else 0.5
    ledger = InferenceLedger(store) if body.record_ledger else None
    pool = store.searchableFacts(agentId=agent, tenantId=tenant)[:max(1, limit)]
    selected = selectMaskedFacts(pool, ratio)
    report = maskAndComplete(
        store, selected, tenantId=tenant, agentId=agent,
        ledger=ledger, record=True if ledger is not None else None,
    )
    recordedIds = list(report.get("ledger", {}).get("reportIds") or [])

    if body.attribute:
        goal = None
        if body.goal_subject and body.goal_predicate:
            goal = {"subject": body.goal_subject,
                    "predicate": body.goal_predicate,
                    "object": body.goal_object}
        elif report["cases"]:
            goal = report["cases"][0]["goal"]
        if goal is not None:
            premiseIds = list(body.premise_ids)
            if not premiseIds and report["cases"]:
                premiseIds = list(report["cases"][0].get("premises") or [])
            attribution = necessaryPremises(
                store, goal, premiseIds, tenantId=tenant, agentId=agent,
                annotated=body.annotated_premise_ids or None,
                ledger=ledger, record=True if ledger is not None else None,
            )
            report["premiseAttribution"] = attribution
            recordedIds += list(
                attribution.get("ledger", {}).get("reportIds") or [])

    if body.iterate_goals:
        def inferGoal(goalText: str) -> Dict[str, Any]:
            parts = [part.strip() for part in str(goalText).split("|")]
            if len(parts) != 3 or not parts[0] or not parts[1]:
                return {"proved": False, "reason": "invalid_goal"}
            proof = proveGoal(
                store, parts[0], parts[1], parts[2],
                tenantId=tenant, agentId=agent,
            )
            if proof.get("proved"):
                return {"proved": True, "fact": parts[2]}
            missing = list(proof.get("missing") or [])
            reason = str((missing[0] or {}).get("reason") or "unproven") \
                if missing else "unproven"
            return {"proved": False, "reason": reason}

        iteration = iterateInference(
            body.iterate_goals, inferGoal,
            budget=body.iterate_budget,
            tenantId=tenant, agentId=agent,
            ledger=ledger, record=True if ledger is not None else None,
        )
        report["iteration"] = iteration
        recordedIds += list(iteration.get("ledger", {}).get("reportIds") or [])

    if ledger is not None:
        report["ledger"] = {
            "recorded": len(recordedIds),
            "reportIds": recordedIds,
        }
    return {"code": 0, "message": "success", "data": report}


@router.get("/outcome/review-candidates")
async def getOutcomeReviewCandidates(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
    limit: int = Query(50, ge=1, le=200),
):
    """低接地事实复核候选（只读）：failure 全列；unevidenced 且低分也列。

    不写状态、不自动退休；供运营/校准台按来源与分数处理。
    """
    from neurova.benchmark.fact_outcome import reviewCandidates
    import neurova.knowledge.foundation as foundation

    store = foundation.get_knowledge_fact_store()
    agent = agent_id if isinstance(agent_id, str) else "default"
    maxItems = int(limit) if isinstance(limit, int) else 50
    rows = store.searchableFacts(
        agentId=agent, tenantId=resolve_tenant(current_user)
    )
    candidates = reviewCandidates(
        rows, lambda row: float(row.get("confidence") or 0.0)
    )
    return {
        "code": 0,
        "message": "success",
        "data": {
            "items": candidates[:maxItems],
            "count": len(candidates),
        },
    }


@router.get("/outcome/source-calibration")
async def getSourceCalibrationReport(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
    bins: int = Query(5, ge=2, le=20),
):
    """M5 每源校准影子读面（admin）：真实采纳结果 → 校准前后 ECE + 自动判定。

    只读：不接融合层、不改各源分数；`decision` 只给出 shadow/on 建议，
    样本不足或 ECE 不达标一律保持 shadow。
    """
    _requireAdmin(current_user)
    from neurova.benchmark.source_calibration import (
        autoCalibrationDecision,
        calibrationReport,
        fitSourceCalibration,
        samplesFromFacts,
    )
    import neurova.knowledge.foundation as foundation

    store = foundation.get_knowledge_fact_store()
    agent = agent_id if isinstance(agent_id, str) else "default"
    binCount = int(bins) if isinstance(bins, int) else 5
    rows = store.searchableFacts(
        agentId=agent, tenantId=resolve_tenant(current_user)
    )
    samples = samplesFromFacts(rows)
    model = fitSourceCalibration(samples, bins=binCount)
    report = calibrationReport(samples, model)
    report["decision"] = autoCalibrationDecision(report)
    return {"code": 0, "message": "success", "data": report}


@router.get("/outcome/prediction-report")
async def getOutcomePredictionReport(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
):
    """O3 生产只读预测评测（admin）：AUC/AP/ECE + 按源分组，不写决策。"""
    _requireAdmin(current_user)
    from neurova.benchmark.fact_outcome import predictionReportFromFacts
    import neurova.knowledge.foundation as foundation

    store = foundation.get_knowledge_fact_store()
    agent = agent_id if isinstance(agent_id, str) else "default"
    facts = store.searchableFacts(
        agentId=agent, tenantId=resolve_tenant(current_user)
    )
    return {
        "code": 0,
        "message": "success",
        "data": predictionReportFromFacts(facts),
    }


@router.get("/outcome/source-trust")
async def getSourceTrustReport(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
):
    """O4 源信任读面（admin）：同源采纳历史 → trust；样本<5 不出现。

    只读：不写画像、不改裁决；供运营查看冲突裁决实际会用的源信任。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.foundation.source_profile import inferTrustBySource
    import neurova.knowledge.foundation as foundation

    store = foundation.get_knowledge_fact_store()
    agent = agent_id if isinstance(agent_id, str) else "default"
    inferred = inferTrustBySource(
        store, agentId=agent, tenantId=resolve_tenant(current_user)
    )
    items = [
        {"sourceType": sourceType, **stats}
        for sourceType, stats in sorted(inferred.items())
    ]
    return {
        "code": 0, "message": "success",
        "data": {"items": items, "count": len(items)},
    }


@router.get("/ontology/readiness")
async def getKnowledgeReadiness(
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """复合就绪探针（P2-2/P2-3，登录可读）：knowledge/data/model 三判据。

    术语/事实/目录/源现值一次报清；只读，不提供启停动作。model_ready 是
    **可选**模型能力体检（P2-3）：env `NEUROVA_ONTOLOGY_MODEL_PROBE` 默认关
    （关=disabled，零网络零成本）；开了才对 LLM 客户端面发一次最小探针，
    失败如实报因。事实源在 `neurova/knowledge/ontology/readiness.py`。
    """
    import os

    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.readiness import knowledgeReadiness

    store = get_knowledge_fact_store()
    if str(os.environ.get("NEUROVA_ONTOLOGY_MODEL_PROBE") or "").strip().lower() \
            in ("1", "true", "on"):
        def modelProbe() -> Dict[str, Any]:
            from neurova.api.endpoints.knowledge_common import resolveAgentLlmClients
            from neurova.mem_core import run_async_safely

            clients = resolveAgentLlmClients(request)
            if not clients:
                return {"ok": False, "detail": "no LLM client configured"}
            for client in clients:
                try:
                    resp = run_async_safely(
                        client.chat([{"role": "user", "content": "ping"}]))
                except Exception:  # noqa: BLE001 - 换下一个候选
                    continue
                content = getattr(resp, "content", "") or ""
                if content.startswith("[LLM Error]"):
                    continue
                return {"ok": True, "detail": "pong"}
            return {"ok": False, "detail": "all LLM clients failed probe"}
    else:
        modelProbe = None

    return {"code": 0, "message": "success",
            "data": knowledgeReadiness(store, _tenantOf(current_user),
                                       modelProbe=modelProbe)}


@router.get("/ontology/audit")
async def getOntologyAudit(
    source_id: str = "",
    stale_days: int = 7,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """数据驱动本体缺口审计（P1-2，仅管理员）：目录/候选队列的缺口与漂移。

    五类信号：uncovered（表无术语链接）/ broken_reference（外键指向目录外表）/
    clash（一术语链接多表）/ stale（pending 超期未审）/ ambiguity（同源同名表）。
    零模型调用、纯只读；每条带跨轮稳定 fingerprint 与建议动作。
    判据单一出处 `neurova/knowledge/ontology/audit.py::auditOntologyCoverage`。
    """
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(status_code=403,
                            detail="本体缺口审计是治理读数面，仅管理员可读")
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.audit import auditOntologyCoverage

    store = get_knowledge_fact_store()
    out = auditOntologyCoverage(store, _tenantOf(current_user),
                                sourceId=str(source_id or "").strip(),
                                staleDays=max(0, int(stale_days)))
    return {"code": 0, "message": "success", "data": out}


@router.get("/ontology/operations")
async def getOntologyOperations(
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
    agent_id: str = Query("default"),
    limit: int = Query(20, ge=1, le=100),
):
    """本体运营读数（UO-4，只读，admin）：使用榜/采纳率/缺口队列/带影响面建议。

    按登录租户 + agent 作用域聚合；缺口队列合并检索脱靶候选与 answerability
    未命中事件；建议只从已观测计数派生（频次/注入数/质量 findings），不自动
    写事实/本体，不把使用热度当排序分。
    """
    _requireAdmin(current_user)
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.operations import operationsReadout

    store = get_knowledge_fact_store()
    return {
        "code": 0,
        "message": "success",
        "data": operationsReadout(
            store, tenantId=_tenantOf(current_user),
            agentId=str(agent_id or "default"), limit=int(limit),
        ),
    }


class AnswerabilityRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    agent_id: str = ""
    use_llm: bool = False


@router.post("/ontology/answerability")
async def checkOntologyAnswerability(
    body: AnswerabilityRequest,
    request: Request,
    current_user: Dict[str, Any] = Depends(get_current_user_or_service),
):
    """实体覆盖预检（P1-3，登录可读）：coverage 低就反问澄清，别硬答。

    只读探针：抽实体（use_llm 可选，缺省确定性分词）→ 对术语/事实主体做
    词面覆盖匹配 → 命中占比。判据单一出处
    `neurova/knowledge/ontology/answerability.py`。UO-4：开启既有 D-03
    `NEUROVA_KB_MISS_CAPTURE`（默认关）时，未命中实体的问题落运营缺口
    事件表（不写事实/本体），`miss_recorded` 如实标注；关闭时零写入。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.ontology.answerability import assessAnswerability
    from neurova.knowledge.ontology.operations import recordAnswerabilityMiss

    store = get_knowledge_fact_store()
    tenant = _tenantOf(current_user)
    llmCall = None
    if body.use_llm:
        try:
            from neurova.api.endpoints.knowledge_common import resolveAgentLlmClients
            from neurova.mem_core import run_async_safely

            clients = resolveAgentLlmClients(request, prefer_agent_id=body.agent_id or None)

            def _call(prompt: str):
                for client in clients:
                    try:
                        resp = run_async_safely(
                            client.chat([{"role": "user", "content": prompt}]))
                    except Exception:  # noqa: BLE001 - 换下一个候选
                        continue
                    content = getattr(resp, "content", "") or ""
                    if content.startswith("[LLM Error]"):
                        continue
                    return content
                return ""

            llmCall = _call if clients else None
        except Exception:  # noqa: BLE001 - LLM 不可用回退确定性分词
            llmCall = None
    result = assessAnswerability(store, body.question, tenantId=tenant,
                                 agentId=body.agent_id or "default",
                                 llmCall=llmCall, threshold=body.threshold)
    missId = recordAnswerabilityMiss(
        store, body.question, result,
        tenantId=tenant, agentId=body.agent_id or "default")
    result["miss_recorded"] = bool(missId)
    return {"code": 0, "message": "success", "data": result}
