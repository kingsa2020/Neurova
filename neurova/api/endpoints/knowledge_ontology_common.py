# -*- coding: utf-8 -*-
"""knowledge_ontology 共享装配 helper（T6 第三刀自端点模块迁出）。

租户解析、管理员门与三件套装配（store/registry/engine）被读面、写面与
知识包面共同使用；收口到这里后，各端点子模块只依赖本模块，不反向依赖
主端点模块（无环）。主模块保留同名再导出，历史导入路径不破。
"""

from typing import Any, Dict

from fastapi import HTTPException

from neurova.core.tenant_scope import resolve_tenant


def _tenantOf(current_user: Dict[str, Any]) -> str:
    """操作者租户：本体读/写面的分区键（缺省 default）。"""
    return resolve_tenant(current_user)


def _actorOf(current_user: Dict[str, Any]) -> str:
    """操作者标识：本体写面审计账的 actor（用户名优先，缺省落 user_id）。"""
    return str(current_user.get("username") or current_user.get("user_id") or "")


def _requireAdmin(current_user: Dict[str, Any]) -> None:
    if str(current_user.get("role") or "") != "admin":
        raise HTTPException(
            status_code=403, detail="本体写面是治理动作，仅管理员可执行")


def _ontologyParts():
    """写面装配：与读面同款三件套，一次拿齐不留第二套装配点。

    引擎必须带**咽喉工厂**：条件类规则登记即求值，推导结论要落库只能走 admit——
    裸造引擎时这条路径当场 400（"推理未接咽喉写入口"），于是"REST 能登记条件类规则"
    只在库里没有匹配事实时成立，一旦有匹配就坏。与生产装配（`admission.py` 里
    种子规则那一处）同形态，不另造第二条推导写入口。
    """
    from neurova.knowledge.foundation import get_knowledge_fact_store
    from neurova.knowledge.foundation.admission import productionAdmissionGate
    from neurova.knowledge.ontology.rule_engine import ForwardChainingEngine
    from neurova.knowledge.ontology.term_registry import OntologyTermRegistry

    store = get_knowledge_fact_store()
    return (store, OntologyTermRegistry(store),
            ForwardChainingEngine(store, gateFactory=lambda st: productionAdmissionGate(st)))


def _landActivity(store: Any, kind: str, actor: Dict[str, Any], action: str,
                  target: Dict[str, Any], basis: str) -> str:
    """变更留痕：操作人、动作、目标、依据（调用方没写就如实空着，不代编）。"""
    return store.insertActivity(
        kind,
        inputs={
            "actor": str(actor.get("user_id") or ""),
            "actor_name": str(actor.get("username") or ""),
            "action": action,
            **target,
        },
        basis=str(basis or ""),
        tenantId=str(actor.get("tenant_id") or "default"),
    )
