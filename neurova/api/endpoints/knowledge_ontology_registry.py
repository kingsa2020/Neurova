# -*- coding: utf-8 -*-
"""领域包/动作/函数/状态机/webhook 端点（T6 第七刀自 knowledge_ontology.py 迁出）。

G5 领域包（归属/完整性/清单/导入）、A4 动作登记、W2 函数登记与计算、
状态机清单/登记、webhook 配置/轮换/模拟/接收/去重读数；本模块只依赖
`knowledge_ontology_common` 与下层 knowledge 包，不反向 import 主模块
（由拆分契约测试反证）。
"""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from neurova.api.auth import get_current_user_or_service
from neurova.api.deps import require_admin
from neurova.api.endpoints.knowledge_ontology_common import (
    _actorOf,
    _landActivity,
    _ontologyParts,
    _tenantOf,
)

router = APIRouter()


@router.get("/ontology/domain-packs/{pack_id}/attribution")
async def get_domain_pack_attribution(
    pack_id: str = Path(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """C2：领域包归属卡（登录可读）——SHA-256/license/upstream/version/termCount。"""
    from neurova.knowledge.ontology.domain_pack import packAttribution

    try:
        card = packAttribution(pack_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"code": 0, "data": card, "request_id": ""}


@router.get("/ontology/domain-packs/{pack_id}/integrity")
async def verify_domain_pack_integrity(
    pack_id: str = Path(...),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """C2：领域包完整性校验（登录可读）——SHA-256 漂移显式报。"""
    from neurova.knowledge.ontology.domain_pack import verifyPackIntegrity

    try:
        result = verifyPackIntegrity(pack_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"code": 0, "data": result, "request_id": ""}


@router.get("/ontology/domain-packs")
async def list_domain_packs(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """G5：可用领域包清单（概要）——前端概览卡片的选项源。"""
    from neurova.knowledge.ontology.domain_pack import availablePacks

    return {"code": 0, "data": availablePacks(), "request_id": ""}


@router.post("/ontology/domain-packs/{pack_id}/import")
async def import_domain_pack(
    request: Request,
    pack_id: str = Path(..., description="领域包标识"),
    current_user: Dict = Depends(require_admin()),
):
    """G5：导入领域包（仅管理员）——seedMissing 只补缺幂等；返回补上条数。"""
    from neurova.knowledge.ontology.domain_pack import importDomainPack

    store, registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    try:
        added = importDomainPack(registry, pack_id, tenantId=tenant,
                                 actorId=_actorOf(current_user))
    except ValueError as exc:
        raise HTTPException(status_code=404 if "未注册领域包" in str(exc) else 400,
                            detail=str(exc))
    # C2：领域包原始字节进不可变工件存储（content-addressed，漂移显式拒由
    # importDomainPack 的登记表把守，这里落的是工件层不可变版本）
    from neurova.knowledge.ontology.artifact_store import putArtifact
    from neurova.knowledge.ontology.domain_pack import packBytes

    artifact = putArtifact(store, "domain_pack", packBytes(pack_id),
                           sourceRef=pack_id, tenantId=tenant)
    _landActivity(store, "ontology_domain_pack_import", current_user, "import",
                  {"pack_id": pack_id, "added": added, "artifact_sha256": artifact["sha256"]}, "")
    return {"code": 0, "message": "success",
            "data": {"pack_id": pack_id, "added": added,
                     "artifact_sha256": artifact["sha256"],
                     "artifact_created": artifact["created"]},
            "request_id": getattr(request.state, "request_id", "")}


@router.get("/ontology/actions")
async def list_ontology_actions(
    risk_tier: Optional[str] = Query(default=None),
    current_user: Dict = Depends(get_current_user_or_service),
):
    """A4：动作清单（登录可读）——Agent/前端查动作声明与风险档。"""
    from neurova.knowledge.ontology.action_registry import getActionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    rows = getActionRegistry(store).list(tenantId=tenant, riskTier=risk_tier)
    return {"code": 0, "data": rows, "request_id": ""}


@router.post("/ontology/actions")
async def create_ontology_action(
    request: Request,
    body: Dict[str, Any],
    admin: Dict = Depends(require_admin()),
):
    """A4：登记动作（仅管理员）——bound_tool 悬空拒、risk_tier 闭集。"""
    from neurova.builtin_tools import get_registered_tool_names

    from neurova.knowledge.ontology.action_registry import getActionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    try:
        item = getActionRegistry(store).upsert(
            str(body.get("action_id") or ""), label=str(body.get("label") or ""),
            definition=str(body.get("definition") or ""),
            paramSchema=body.get("param_schema") or {},
            boundTool=str(body.get("bound_tool") or ""),
            riskTier=str(body.get("risk_tier") or "low"),
            enabled=bool(body.get("enabled", True)), tenantId=tenant,
            registeredTools=list(get_registered_tool_names()),
            # W4：动作语义三段（v45）——登记即校验（谓词在册/形状闭集）
            precondition=body.get("precondition") or {},
            impact=body.get("impact") or [],
            stateChange=body.get("state_change") or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": item, "request_id": ""}


@router.delete("/ontology/actions/{action_id}")
async def delete_ontology_action(
    action_id: str = Path(...),
    admin: Dict = Depends(require_admin()),
):
    """A4：删除动作（仅管理员）。"""
    from neurova.knowledge.ontology.action_registry import getActionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    if not getActionRegistry(store).drop(action_id, tenantId=tenant):
        raise HTTPException(status_code=404, detail=f"动作未登记: {action_id}")
    return {"code": 0, "data": {"action_id": action_id}, "request_id": ""}


@router.get("/ontology/functions")
async def list_ontology_functions(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W2：函数清单（登录可读）——表达式/物化档/启用态读数。"""
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    rows = FunctionRegistry(store).list(tenantId=tenant, includeDisabled=True)
    return {"code": 0, "data": rows, "request_id": ""}


@router.post("/ontology/functions")
async def create_ontology_function(
    body: Dict[str, Any],
    admin: Dict = Depends(require_admin()),
):
    """W2：登记函数（仅管理员）——登记即编译（白名单外节点/未知符号/越界谓词
    400 原样回显），output_predicate 须在注册表（B-10）。"""
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    try:
        item = FunctionRegistry(store).register(
            functionId=str(body.get("function_id") or ""), tenantId=tenant,
            exprText=str(body.get("expr_text") or ""),
            outputPredicate=str(body.get("output_predicate") or ""),
            inputBindings=body.get("input_bindings") or {},
            scope=body.get("scope") or {},
            materialization=str(body.get("materialization") or "observe"),
            label=str(body.get("label") or ""),
            definition=str(body.get("definition") or ""),
            enabled=bool(body.get("enabled", True)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": item, "request_id": ""}


@router.post("/ontology/functions/{function_id}/compute")
async def compute_ontology_function(
    function_id: str = Path(...),
    body: Dict[str, Any] = None,
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W2：函数 dry 求值（登录可读，只读零落库）——与 MCP ontology_compute
    同一 FunctionEngine.dryEval 单源；selector 超行上限结构化拒绝（D1）。"""
    from neurova.knowledge.ontology.function_engine import FunctionEngine

    store, _registry, _engine = _ontologyParts()
    payload = body or {}
    try:
        result = FunctionEngine(store).dryEval(
            function_id, subject=str(payload.get("subject") or ""),
            tenantId=_tenantOf(current_user))
    except LookupError:
        raise HTTPException(status_code=404, detail=f"函数未登记: {function_id}")
    if result.get("rejected"):
        return {"code": 0, "data": result, "request_id": ""}
    return {"code": 0, "data": result, "request_id": ""}


@router.delete("/ontology/functions/{function_id}")
async def delete_ontology_function(
    function_id: str = Path(...),
    admin: Dict = Depends(require_admin()),
):
    """W2：删函数（仅管理员）——按源撤回其全部结论（derivation_ledger 单源）。"""
    from neurova.knowledge.ontology.function_registry import FunctionRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    try:
        FunctionRegistry(store).delete(function_id, tenantId=tenant)
    except LookupError:
        raise HTTPException(status_code=404, detail=f"函数未登记: {function_id}")
    return {"code": 0, "data": {"function_id": function_id}, "request_id": ""}


@router.get("/ontology/state-machines")
async def list_state_machines(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """W3：状态机清单（登录可读）——states/transitions/event_bindings 读数。"""
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(current_user)
    rows = StateMachineRegistry(store).list(tenantId=tenant, includeDisabled=True)
    return {"code": 0, "data": rows, "request_id": ""}


@router.post("/ontology/state-machines")
async def create_state_machine(
    body: Dict[str, Any],
    admin: Dict = Depends(require_admin()),
):
    """W3：登记状态机（仅管理员）——闭集校验（states 外名字登记即拒）。"""
    from neurova.knowledge.ontology.state_machine_registry import StateMachineRegistry

    store, _registry, _engine = _ontologyParts()
    tenant = _tenantOf(admin)
    try:
        item = StateMachineRegistry(store).register(
            termId=str(body.get("term_id") or ""), tenantId=tenant,
            states=body.get("states") or [],
            transitions=body.get("transitions") or [],
            initialState=str(body.get("initial_state") or ""),
            eventBindings=body.get("event_bindings") or [],
            enabled=bool(body.get("enabled", True)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"code": 0, "data": item, "request_id": ""}


@router.get("/ontology/webhook/config")
async def get_webhook_config(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """U5：webhook 接收面读数——enabled＋密钥指纹（SHA-256 前缀掩码，绝不回明文）。"""
    import hashlib
    import os

    from neurova.knowledge.enterprise.webhook_receiver import (
        WEBHOOK_ENV,
        WEBHOOK_SECRET_ENV,
        webhookEnabled,
    )

    secret = os.environ.get(WEBHOOK_SECRET_ENV, "")
    fingerprint = hashlib.sha256(secret.encode("utf-8")).hexdigest()[:12] if secret else ""
    return {"code": 0,
            "data": {"enabled": webhookEnabled(), "secret_env": WEBHOOK_SECRET_ENV,
                     "enabled_env": WEBHOOK_ENV, "secret_fingerprint": fingerprint},
            "request_id": ""}


@router.post("/ontology/webhook/rotate")
async def rotate_webhook_secret(
    admin: Dict = Depends(require_admin()),
):
    """U5：签名密钥轮换（admin）——进程内 env 指针写新随机值，回新指纹。

    部署面的持久化仍走环境变量指针（凭据不进库不进前端，AGENTS.md §3 同源）。
    """
    import hashlib
    import os
    import secrets

    from neurova.knowledge.enterprise.webhook_receiver import WEBHOOK_SECRET_ENV

    newSecret = secrets.token_hex(32)
    os.environ[WEBHOOK_SECRET_ENV] = newSecret
    fingerprint = hashlib.sha256(newSecret.encode("utf-8")).hexdigest()[:12]
    return {"code": 0, "data": {"secret_fingerprint": fingerprint}, "request_id": ""}


@router.post("/ontology/webhook/simulate")
async def simulate_webhook_push(
    body: Dict[str, Any],
    current_user: Dict = Depends(get_current_user_or_service),
):
    """U5：模拟推送三态——ok / duplicate（同幂等键二次推送零二次写）/
    bad_signature（坏签名拒收）。回执是接收器原话（含诚实拒绝），不加工。"""
    import json
    import os
    import time
    import uuid

    from neurova.knowledge.enterprise.webhook_receiver import (
        WEBHOOK_SECRET_ENV,
        WebhookReceiver,
        computeSignature,
    )
    from neurova.knowledge.foundation import get_knowledge_fact_store

    mode = str(body.get("mode") or "ok")
    if mode not in ("ok", "duplicate", "bad_signature"):
        raise HTTPException(status_code=400,
                            detail=f"mode 须为 ok/duplicate/bad_signature，得到 {mode!r}")
    secret = os.environ.get(WEBHOOK_SECRET_ENV, "")
    store = get_knowledge_fact_store()
    receiver = WebhookReceiver(store, secret=secret, sourceId="sim:webhook",
                               agentId="default", tenantId=_tenantOf(current_user))
    payload = json.dumps({
        "idempotency_key": "sim-" + uuid.uuid4().hex,
        "subject": "模拟主体", "predicate": "is_a", "object": "concept",
    }, ensure_ascii=False).encode("utf-8")
    ts = int(time.time())
    signature = computeSignature(payload, ts, secret)
    if mode == "bad_signature":
        signature = "0" * 64 if signature[0] != "0" else "1" * 64
    first = receiver.handle(payload, ts, signature)
    result: Dict[str, Any] = {"mode": mode, "first": first}
    if mode == "duplicate":
        # 同一幂等键立即重推：去重面应答"零二次写"
        result["second"] = receiver.handle(payload, ts, signature)
    return {"code": 0, "data": result, "request_id": ""}


@router.post("/ontology/webhook/receive")
async def receive_webhook_push(request: Request):
    """P2-9：企业 webhook 入站接收——外部系统唯一的推送 URL。

    **公开路由**：不走 JWT，由 `WebhookReceiver` 的 HMAC-SHA256 签名校验把关
    （fail-closed：无有效签名一律拒收；时间戳 ±300s 窗口拒重放；幂等键
    (source_id, idempotency_key) 去重拒二次写；接收面缺省 off，env 显式开）。
    HTTP 恒 200，验签/去重/admit 的结论都在回执里如实带出（接收器原话，
    不加工）——不借状态码区分"拒收原因"，也不给坏请求重试风暴的抓手。

    请求契约：
    - 头 `X-Neurova-Signature`：`HMAC-SHA256(body + timestamp, secret)` 的 hex
      （与 `computeSignature`/simulate 同一算法）。
    - 头 `X-Neurova-Timestamp`：unix 秒（重放窗口见 TIMESTAMP_WINDOW_SECONDS）。
    - 头 `X-Neurova-Source`（可选）：源标识，进幂等键；缺省 "webhook"。
    - 头 `X-Neurova-Tenant`（可选）：租户分区；缺省 "default"。
    - 体：JSON `{"idempotency_key", "subject", "predicate", "object"}`。
    - secret：源配置面 env（`NEUROVA_KB_WEBHOOK_SECRET`），与 rotate/simulate 单源。
    """
    import os

    from neurova.knowledge.enterprise.webhook_receiver import (
        WEBHOOK_SECRET_ENV,
        WebhookReceiver,
    )
    from neurova.knowledge.foundation import get_knowledge_fact_store

    body = await request.body()
    signature = request.headers.get("X-Neurova-Signature", "")
    timestamp = request.headers.get("X-Neurova-Timestamp", "")
    sourceId = request.headers.get("X-Neurova-Source", "webhook")
    tenantId = request.headers.get("X-Neurova-Tenant", "default")
    store = get_knowledge_fact_store()
    receiver = WebhookReceiver(store, secret=os.environ.get(WEBHOOK_SECRET_ENV, ""),
                               sourceId=str(sourceId or "webhook"),
                               agentId="default", tenantId=str(tenantId or "default"))
    receipt = receiver.handle(body, timestamp, signature)
    return {"code": 0, "data": receipt, "request_id": ""}


@router.get("/ontology/webhook/dedup-stats")
async def get_webhook_dedup_stats(
    current_user: Dict = Depends(get_current_user_or_service),
):
    """U5：幂等去重台账读数（行数＋源数）——表随 v49 步就绪，未消费即 0。"""
    from neurova.knowledge.foundation import get_knowledge_fact_store

    store = get_knowledge_fact_store()
    rows = store.queryReadOnly(
        "SELECT COUNT(*) AS n, COUNT(DISTINCT source_id) AS s"
        " FROM enterprise_webhook_dedup")
    return {"code": 0, "data": {"rows": rows[0]["n"], "sources": rows[0]["s"]},
            "request_id": ""}
