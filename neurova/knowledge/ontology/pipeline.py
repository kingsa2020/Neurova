"""本体构建流水线（B6）与候选事实 dry-run 校验路径（B2）的共享落点。

dry-run 校验路径**只有一份**（本模块 `dryRunFactCandidates`）：
  * 逐条候选构造 `AdmissionRequest`——evidenceText 与 assertions 留空。dry-run
    没有证据可核，逐字可核闸的契约是"没声明就不查、也不自称查过"（admission
    `_checkVerifiability`），这里同样不假装验过；
  * subjectKey 缺省时按**规范标签精确匹配**已有主体（只读，不 similarity、不
    alias——那两条是写入链消解段的本职，dry-run 不替调用方猜身份）；匹配不到
    传空串。空 subjectKey 落在写入链上是"新建主体、未挂类型"，dry-run 据此
    如实补一条 unregistered(domain) 发现，消息形态沿用 validation.py；
  * 调 `OntologyValidationReport(registry).findings(...)`——五条校验判据的唯一
    事实源仍是 validation.py，本模块不复制任何一条校验规则。

violation 在 dry-run 里**不抛异常**：只读出口（B2 `/ontology/validate`）的职责
是如实报告，拒写是唯一写咽喉的职责；B6 的 `OntologyPipeline.run` 拿这里的
violations 当整批闸——任一候选违规即整批拒绝、零落盘。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Callable, Dict, List, Optional, Sequence

from neurova.core.logger import get_logger
from neurova.knowledge.foundation.admission import AdmissionRequest

logger = get_logger(__name__)
from neurova.core.time_utils import nowIso as _now
from neurova.core.tenant_scope import resolve_tenant

from .rule_engine import ForwardChainingEngine
from .schema_evidence import SCHEMA_EVIDENCE_MODES, validateSchemaEditEvidence
from .shapes import ShapeRegistry
from .term_registry import OntologyTermRegistry
from .validation import OntologyValidationReport

#: 本体流水线基线在 `knowledge_baselines.scope` 上的分区值（复用既有表，无新表）
ONTOLOGY_PIPELINE_SCOPE = "ontology_pipeline"



def _exactSubjectKey(store: Any, agentId: str, tenantId: str, label: str) -> str:
    """规范标签精确匹配已有主体（只读）。匹配不到回空串，让 findings 如实报。"""
    from ..foundation.knowledge_facts import normalizeLabel

    normalized = normalizeLabel(str(label or ""))
    if not normalized:
        return ""
    for row in store.listSubjects(str(agentId or ""), tenantId=tenantId):
        if str(row.get("normalized_label") or "") == normalized:
            return str(row.get("subject_key") or "")
    return ""


def _unregisteredSubjectFinding(subjectLabel: str, predicate: str) -> Dict[str, Any]:
    """空 subjectKey 的如实投影：写入链会新建主体（必无类型），定义域无从校验。

    消息形态沿用 validation.py 的 unregistered(domain) 行——这里只补
    "dry-run 眼里还没有这个主体"这一事实，不发明新判据、不改任何违规语义。
    """
    return {
        "kind": "unregistered",
        "rule": "domain",
        "message": "主体 %s 未登记（dry-run 时点无此主体），定义域无法校验" % subjectLabel,
        "term_id": predicate,
        "subject_key": "",
    }


def dryRunFactCandidates(
    store: Any,
    agentId: str,
    tenantId: str,
    factCandidates: Optional[List[Dict[str, Any]]] = None,
    registry: Any = None,
    report: Any = None,
) -> List[Dict[str, Any]]:
    """B2/B6 共用的只读校验路径（唯一实现，教义第 6 条）。

    逐条候选回一行 `{index, subjectKey, findings, violations, verdict}`；
    verdict ∈ {"pass", "violation"}，unregistered 不构成 violation（保守原则）。
    纯只读：不建主体、不落事实、不写活动。
    """
    tenant = str(tenantId or "default")
    registry = registry if registry is not None else OntologyTermRegistry(store)
    if report is None:
        from .shapes import ShapeRegistry
        report = OntologyValidationReport(registry, shapes=ShapeRegistry(store)) if store is not None else OntologyValidationReport(registry)
    rows: List[Dict[str, Any]] = []
    for index, candidate in enumerate(factCandidates or []):
        subjectLabel = str(candidate.get("subjectLabel") or "").strip()
        predicate = str(candidate.get("predicateTermId") or "").strip()
        subjectKey = str(candidate.get("subjectKey") or "").strip()
        if not subjectKey:
            subjectKey = _exactSubjectKey(store, agentId, tenant, subjectLabel)
        request = AdmissionRequest(
            agentId=str(agentId or ""),
            tenantId=tenant,
            subjectLabel=subjectLabel,
            predicateTermId=predicate,
            objectTerm=str(candidate.get("objectTerm") or ""),
            qualifier=dict(candidate.get("qualifier") or {}),
            validFrom=candidate.get("validFrom") or candidate.get("valid_from"),
            validUntil=candidate.get("validUntil") or candidate.get("valid_until"),
            recordKind="triple",
            evidenceText="",
            assertions=[],
        )
        findings = report.findings(request, subjectKey)
        if not subjectKey:
            findings = [_unregisteredSubjectFinding(subjectLabel, predicate)] + [
                f for f in findings
                if not (f.get("kind") == "unregistered" and f.get("rule") == "domain")
            ]
        violations = [f for f in findings if f.get("kind") == "violation"]
        # dry-run 与写咽喉共用 a0：否则同一候选会“干跑 pass、实写 400”。
        from ..foundation.admission import nonEffectiveWindowReason

        dupe = None
        if store is not None and subjectKey:
            try:
                dupe = store.findFactByTriple(
                    str(agentId or ""), subjectKey, predicate,
                    str(candidate.get("objectTerm") or ""),
                    dict(candidate.get("qualifier") or {}), tenant)
            except Exception:  # noqa: BLE001 - 读旧行失败让后续写侧如实报错
                dupe = None
        reason = nonEffectiveWindowReason(request, dupe=dupe)
        if reason:
            violations.append({
                "kind": "violation",
                "rule": "state_new_not_effective",
                "message": reason,
                "subject_key": subjectKey,
            })
        rows.append({
            "index": index,
            "subjectKey": subjectKey,
            "findings": findings,
            "violations": violations,
            "verdict": "violation" if violations else "pass",
        })
    return rows


class OntologyPipeline:
    """本体构建流水线（B6）：术语 upsert ＋ 规则登记 ＋ 候选事实 dry-run 一次成版。

    单批次原子的实现口径（在既有组件各自的事务之上，不改它们）：
      * 拒绝零落盘——候选**先全部** dry-run（复用 B2 路径），任一 violation
        整批拒绝，此刻还没有任何写入；
      * 应用不落半态——术语/规则逐条应用并记账，中途失败**回滚本批已应用**的
        变更再抛错；基线快照最后写，没有基线行就等于没有"发布"过；
      * 基线复用 `knowledge_baselines`（scope=`ontology_pipeline`），快照存
        应用后的 terms/rules 全量声明，作为回滚点与 diff 端点。
    """

    _TERM_DIFF_FIELDS = ("kind", "label", "parent_term_id", "domain_terms",
                         "range_terms", "range_kinds", "cardinality",
                         "disjoint_with", "required_props",
                         "inverse_of", "symmetric", "transitive", "aliases",
                         "external_iris", "definition", "datatype",
                         "deprecated", "replaced_by",
                         "identity_keys", "labels", "alt_labels", "module",
                         "qualifier_schema", "version")
    # 规则的 diff 只看**声明**字段。stratification_level / depends_on 是引擎按
    # 当前规则图派生的记账值（重登记时会把自身旧行计入 producer，层号随之
    # 0→1）——同声明重放被它们判成"变更"，幂等 rerun 的 diff 就永远不空。
    _RULE_DIFF_FIELDS = ("head_predicate", "head_subject_var", "head_object_const",
                         "body", "negated_predicates", "enabled", "version",
                         "materialization")

    def __init__(self, store: Any, registry: Any = None, engine: Any = None,
                 validator: Any = None) -> None:
        self._store = store
        self._registry = registry if registry is not None else OntologyTermRegistry(store)
        self._engine = engine if engine is not None else ForwardChainingEngine(store)
        self._validator = validator if validator is not None \
            else OntologyValidationReport(
                self._registry,
                shapes=(ShapeRegistry(self._store)
                        if getattr(self, "_store", None) is not None else None))

    def run(
        self,
        agentId: str,
        tenantId: str = "default",
        termUpserts: Optional[List[Dict[str, Any]]] = None,
        ruleRegistrations: Optional[List[Dict[str, Any]]] = None,
        factCandidates: Optional[List[Dict[str, Any]]] = None,
        createdBy: str = "",
        reason: str = "",
        refreshCommunities: bool = True,
        evidenceMode: str = "shadow",
    ) -> Dict[str, Any]:
        """一批变更成版。返回 `{accepted, baselineId, applied, summary[, rejections, communities, evidence]}`。"""
        tenant = str(tenantId or "default")
        termUpserts = list(termUpserts or [])
        ruleRegistrations = list(ruleRegistrations or [])
        factCandidates = list(factCandidates or [])
        for index, candidate in enumerate(factCandidates):
            if not str(candidate.get("subjectLabel") or "").strip() \
                    or not str(candidate.get("predicateTermId") or "").strip():
                raise ValueError(
                    "factCandidates[%d] 缺 subjectLabel/predicateTermId，无法 dry-run"
                    % index)

        mode = str(evidenceMode or "shadow").strip().lower()
        if mode not in SCHEMA_EVIDENCE_MODES:
            raise ValueError("evidenceMode 仅允许 %s，收到 %r"
                             % (" / ".join(SCHEMA_EVIDENCE_MODES), evidenceMode))
        evidenceReport: Optional[Dict[str, Any]] = None
        if mode != "off":
            evidenceEntries = [
                {**spec, "targetType": "term",
                 "targetId": str(spec.get("termId") or "").strip()}
                for spec in termUpserts
            ] + [
                {**spec, "targetType": "rule",
                 "targetId": str(spec.get("ruleId") or "").strip()}
                for spec in ruleRegistrations
            ]
            evidenceReport = validateSchemaEditEvidence(
                self._store, tenant, evidenceEntries,
                registry=self._registry, engine=self._engine)
            evidenceReport["mode"] = mode
            if mode == "enforce" and evidenceReport["verdict"] == "fail":
                return {
                    "accepted": False,
                    "baselineId": "",
                    "applied": {"terms": 0, "rules": 0, "facts": 0},
                    "rejections": [],
                    "evidence": evidenceReport,
                    "summary": "整批拒绝：schema 编辑证据校验未通过（%d/%d 项），零落盘"
                               % (evidenceReport["summary"]["fail"],
                                  len(evidenceEntries)),
                }

        # 非 default 租户的种子按本租户幂等补齐（与写咽喉首跳同款；default 已由
        # 注册表构造期种过）——这是基础设施补种，不属于"候选落盘"。
        if tenant != "default":
            self._validator.ensureTenantSeeds(tenant)
            self._engine.ensureRuleSeeds(tenant)

        # ① 先全部 dry-run：任一违规整批拒绝，零落盘
        dryRunRows = dryRunFactCandidates(
            self._store, agentId, tenant, factCandidates,
            registry=self._registry, report=self._validator)
        rejections = [row for row in dryRunRows if row["violations"]]
        if rejections:
            rejected = {
                "accepted": False,
                "baselineId": "",
                "applied": {"terms": 0, "rules": 0, "facts": 0},
                "rejections": rejections,
                "summary": "整批拒绝：%d/%d 条候选事实违规，零落盘"
                           % (len(rejections), len(dryRunRows)),
            }
            if evidenceReport is not None:
                rejected["evidence"] = evidenceReport
            return rejected

        # ② 依次应用术语 upsert 与规则登记（registerRule 只登记，不触发求值）
        appliedTermIds: List[str] = []
        appliedRuleIds: List[str] = []
        pendingChanges: List[Dict[str, Any]] = []
        try:
            for spec in termUpserts:
                # 部分声明合并走注册表单点（declarePartial）：批次没写的栏保留现值，
                # 与 REST PUT 同一口径，不在这里抄第二份字段清单。
                termId = str(spec.get("termId") or "").strip()
                beforeTerm = self._registry.term(termId, tenantId=tenant)
                term = self._registry.declarePartial(
                    termId,
                    str(spec.get("kind") or "").strip(),
                    dict(spec), tenantId=tenant, recordChange=False)
                appliedTermIds.append(term["term_id"])
                pendingChanges.append({
                    "targetType": "term", "targetId": term["term_id"],
                    "action": "update" if beforeTerm else "create",
                    "before": beforeTerm or {}, "after": term,
                    "reason": str(spec.get("rationale") or reason or "")})
            for spec in ruleRegistrations:
                ruleId = str(spec.get("ruleId") or "").strip()
                beforeRule = self._engine.rule(ruleId, tenantId=tenant)
                rule = self._engine.registerRule(
                    ruleId,
                    str(spec.get("headPredicate") or "").strip(),
                    list(spec.get("body") or []),
                    headSubjectVar=str(spec.get("headSubjectVar") or "X"),
                    headObjectConst=str(spec.get("headObjectConst") or ""),
                    materialization=str(spec.get("materialization") or "observe"),
                    enabled=bool(spec.get("enabled", True)),
                    version=str(spec.get("version") or "v1"), tenantId=tenant,
                    recordChange=False)
                appliedRuleIds.append(rule["rule_id"])
                pendingChanges.append({
                    "targetType": "rule", "targetId": rule["rule_id"],
                    "action": "update" if beforeRule else "create",
                    "before": beforeRule or {}, "after": rule,
                    "reason": str(spec.get("rationale") or reason or "")})
        except ValueError as exc:
            rollback = self._rollbackApplied(appliedTermIds, appliedRuleIds, tenant)
            raise ValueError(
                "本体流水线应用失败，本批已回滚（不落半态）：%s；回滚回执：%s"
                % (exc, json.dumps(rollback, ensure_ascii=False))) from exc

        applied = {"terms": len(appliedTermIds), "rules": len(appliedRuleIds),
                   "facts": len(factCandidates)}

        # ③ 基线快照：应用后的 terms/rules 全量声明（回滚点即发布点）
        baselineId = "kb_%s" % uuid.uuid4().hex[:12]
        from .shapes import ShapeRegistry

        snapshot = {
            "terms": self._registry.terms(tenantId=tenant),
            "rules": self._engine.rules(tenantId=tenant),
            # B12 L8：shapes 入快照——回滚才能逐字恢复三者
            "shapes": ShapeRegistry(self._store).list(tenantId=tenant),
            "agentId": str(agentId or ""),
            "applied": applied,
        }
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope

        scope = TenantScope(tenant.strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        with self._store._lock, self._store._conn:
            try:
                connection.execute(
                    "INSERT INTO knowledge_baselines (baseline_id, scope, scope_key,"
                    " snapshot_json, created_by, reason, created_at, tenant_id)"
                    " VALUES (:baselineId, :scope, :scopeKey, :snapshotJson,"
                    " :createdBy, :reason, :createdAt, :__tenantScope)",
                    {"baselineId": baselineId, "scope": ONTOLOGY_PIPELINE_SCOPE,
                     "scopeKey": str(agentId or ""),
                     "snapshotJson": json.dumps(
                         snapshot, ensure_ascii=False, sort_keys=True),
                     "createdBy": str(createdBy or ""), "reason": str(reason or ""),
                     "createdAt": _now()})
            finally:
                connection.close()
        from .change_log import recordOntologyChange

        for change in pendingChanges:
            recordOntologyChange(
                self._store, tenantId=tenant, actor=str(createdBy or ""),
                action=change["action"], targetType=change["targetType"],
                targetId=change["targetId"], before=change["before"],
                after=change["after"],
                reason=str(change.get("reason") or reason or ""),
                baselineId=baselineId)
        result = {
            "accepted": True,
            "baselineId": baselineId,
            "applied": applied,
            "summary": "应用术语 %d 条、规则 %d 条；候选事实 %d 条 dry-run 全部通过，"
                       "基线已冻结" % (len(appliedTermIds), len(appliedRuleIds),
                                       len(factCandidates)),
        }
        if evidenceReport is not None:
            result["evidence"] = evidenceReport
        if refreshCommunities:
            # C5：落盘后社区图增量维护（fail-soft，不影响流水线主结果）
            result["communities"] = self._refreshCommunities(agentId, tenant)
        return result

    def _refreshCommunities(self, agentId: str, tenant: str) -> Dict[str, Any]:
        """C5：社区图增量维护（fail-soft）——摘要缺省/检测失败只记读数，
        绝不影响本体流水线主结果。"""
        try:
            from ..community_graph import CommunityGraphBuilder

            return CommunityGraphBuilder(
                self._store, agentId=str(agentId or "default"),
                tenantId=tenant).rebuildIfDrifted()
        except Exception as exc:  # noqa: BLE001 — 刷新失败点名，不静默
            return {"refreshed": False, "error": type(exc).__name__}

    def _rollbackApplied(self, appliedTermIds: List[str], appliedRuleIds: List[str],
                         tenantId: str) -> Dict[str, Any]:
        """应用中途失败的补偿：逆序撤掉本批已登记的规则与术语。"""
        failures: List[Dict[str, Any]] = []
        for ruleId in reversed(appliedRuleIds):
            try:
                self._engine.dropRule(ruleId, "本体流水线应用失败回滚",
                                      tenantId=tenantId, recordChange=False)
            except Exception as exc:  # noqa: BLE001 — 回滚失败点名，不静默
                failures.append({"kind": "rule", "id": ruleId, "reason": type(exc).__name__})
        for termId in reversed(appliedTermIds):
            try:
                self._registry.dropTerm(termId, tenantId=tenantId, recordChange=False)
            except Exception as exc:  # noqa: BLE001 — 回滚失败点名，不静默
                failures.append({"kind": "term", "id": termId, "reason": type(exc).__name__})
        return {"terms": list(appliedTermIds), "rules": list(appliedRuleIds),
                "failures": failures}

    def diff(self, fromBaselineId: str,
             toBaselineId: Optional[str] = None) -> Dict[str, Any]:
        """两基线间 terms/rules 差异；`toBaselineId` 缺省对比当前实况（toState=live）。"""
        fromRow = self._store.baseline(str(fromBaselineId or "").strip())
        if fromRow is None:
            raise LookupError("基线不存在: %s" % fromBaselineId)
        if str(fromRow.get("scope") or "") != ONTOLOGY_PIPELINE_SCOPE:
            raise ValueError(
                "基线 %s 不是本体流水线基线（scope=%r）——事实基线不参与 terms/rules diff"
                % (fromBaselineId, fromRow.get("scope")))
        tenant = str(fromRow.get("tenant_id") or "default")
        fromSnapshot = fromRow.get("snapshot") or {}
        if toBaselineId:
            toRow = self._store.baseline(str(toBaselineId).strip())
            if toRow is None:
                raise LookupError("基线不存在: %s" % toBaselineId)
            if str(toRow.get("scope") or "") != ONTOLOGY_PIPELINE_SCOPE:
                raise ValueError(
                    "基线 %s 不是本体流水线基线（scope=%r）"
                    % (toBaselineId, toRow.get("scope")))
            if str(toRow.get("tenant_id") or "default") != tenant:
                raise ValueError(
                    "跨租户基线 diff 拒绝：%s（%s）vs %s（%s）"
                    % (fromBaselineId, tenant, toBaselineId, toRow.get("tenant_id")))
            toState = "baseline"
            toTerms = (toRow.get("snapshot") or {}).get("terms") or []
            toRules = (toRow.get("snapshot") or {}).get("rules") or []
            toBaselineOut = str(toRow.get("baseline_id") or "")
        else:
            toState = "live"
            toTerms = self._registry.terms(tenantId=tenant)
            toRules = self._engine.rules(tenantId=tenant)
            toBaselineOut = ""

        def delta(fromRows: List[Dict[str, Any]], toRows: List[Dict[str, Any]],
                  idKey: str, fields: tuple) -> Dict[str, Any]:
            fromMap = {row[idKey]: row for row in fromRows}
            toMap = {row[idKey]: row for row in toRows}
            projection = lambda row: {name: row.get(name) for name in fields}
            added = sorted(set(toMap) - set(fromMap))
            removed = sorted(set(fromMap) - set(toMap))
            changed = [
                {"id": key, "from": projection(fromMap[key]),
                 "to": projection(toMap[key])}
                for key in sorted(set(fromMap) & set(toMap))
                if projection(fromMap[key]) != projection(toMap[key])]
            return {"added": added, "removed": removed, "changed": changed}

        result = {
            "fromBaselineId": str(fromRow.get("baseline_id") or ""),
            "toBaselineId": toBaselineOut,
            "toState": toState,
            "tenantId": tenant,
            "terms": delta(fromSnapshot.get("terms") or [], toTerms,
                           "term_id", self._TERM_DIFF_FIELDS),
            "rules": delta(fromSnapshot.get("rules") or [], toRules,
                           "rule_id", self._RULE_DIFF_FIELDS),
        }
        # P2-2：diff → 四态影响预标注（纯展示/审批辅助；diff 是唯一生产方）。
        from .semver import impactOfDiff

        result["impact"] = impactOfDiff(result)
        return result

    def rollback(self, toBaselineId: str, tenantId: str = "default",
                 actor: str = "") -> Dict[str, Any]:
        """回滚到基线（B12 L8）：terms/rules/shapes 逐字恢复＋变更审计＋账本撤销。

        快照里有的行恢复（register/INSERT OR REPLACE），快照里没有而现在有的行
        删除；删除术语前过 impactOf 影响（被引用的不删，记录进审计账 reasons）。
        恢复后的规则重推一轮（fireAll），受影响的旧推导经账本精确撤销。
        """
        from .shapes import ShapeRegistry
        from .change_log import ChangeLog

        row = self._store.baseline(str(toBaselineId or "").strip())
        if row is None:
            raise LookupError("基线不存在: %s" % toBaselineId)
        snapshot = row.get("snapshot") or {}
        tenant = str(tenantId or "default")
        # KNOW-05：任何写入前校验快照租户与目标租户一致——他租户本体快照
        # 不得经回滚写进本租户（与 diff 的跨租户拒绝同一口径）。
        if resolve_tenant(row) != tenant:
            raise ValueError(
                "跨租户回滚拒绝：基线 %s 属于租户 %r，目标租户 %r"
                % (toBaselineId, resolve_tenant(row), tenant))
        failures: List[Dict[str, Any]] = []
        with self._store.batchScope():
            shapesRegistry = ShapeRegistry(self._store)
            log = ChangeLog(self._store)
            restored = {"terms": 0, "rules": 0, "shapes": 0}

            snapTerms = {t["term_id"]: t for t in (snapshot.get("terms") or [])}
            for currentId in [t["term_id"] for t in self._registry.terms(tenantId=tenant)]:
                if currentId not in snapTerms:
                    impact = self._registry.impactOf(currentId, tenantId=tenant)
                    # 与 API 删除面同一判据（knowledge_ontology._impactBlocksDelete 同源）：
                    # 被事实/主体类型/子术语引用的不删，进审计账 reasons
                    blocked = (impact.get("fact_count") or impact.get("typed_subject_count")
                               or impact.get("child_terms"))
                    if not blocked:
                        currentTerm = self._registry.term(currentId, tenantId=tenant)
                        try:
                            self._registry.dropTerm(currentId, tenantId=tenant,
                                                    recordChange=False)
                        except Exception as exc:  # noqa: BLE001 - 失败进回执，不静默吞
                            failures.append({"kind": "term", "id": currentId,
                                             "reason": str(exc)})
                        else:
                            log.append(tenantId=tenant, actor=actor, action="rollback_delete",
                                       targetType="term", targetId=currentId,
                                       beforeJson=currentTerm or {}, afterJson={},
                                       reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
            for termId, spec in sorted(snapTerms.items()):
                current = self._registry.term(termId, tenantId=tenant)
                if current != spec:
                    self._registry.register(
                        termId, spec["kind"], label=spec.get("label", ""),
                        parentTermId=spec.get("parent_term_id"),
                        domain=spec.get("domain_terms"), rangeTerms=spec.get("range_terms"),
                        rangeKinds=spec.get("range_kinds"),
                        cardinality=spec.get("cardinality"),
                        disjointWith=spec.get("disjoint_with"),
                        requiredProps=spec.get("required_props"),
                        inverseOf=spec.get("inverse_of"), symmetric=spec.get("symmetric", False),
                        transitive=spec.get("transitive", False),
                        aliases=spec.get("aliases"), externalIris=spec.get("external_iris"),
                        definition=spec.get("definition") or "", datatype=spec.get("datatype") or "",
                        deprecated=spec.get("deprecated", False),
                        replacedBy=spec.get("replaced_by", ""),
                        identityKeys=spec.get("identity_keys"),
                        labels=spec.get("labels"), altLabels=spec.get("alt_labels"),
                        module=spec.get("module", ""), qualifierSchema=spec.get("qualifier_schema"),
                        version=spec.get("version", "v1"), tenantId=tenant,
                        recordChange=False)
                    log.append(tenantId=tenant, actor=actor, action="rollback_restore",
                               targetType="term", targetId=termId,
                               beforeJson=current, afterJson=spec,
                               reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
                    restored["terms"] += 1

            snapRules = {r["rule_id"]: r for r in (snapshot.get("rules") or [])}
            for currentId in [r["rule_id"] for r in self._engine.rules(tenantId=tenant)]:
                if currentId not in snapRules:
                    currentRule = self._engine.rule(currentId, tenantId=tenant)
                    self._engine.dropRule(currentId, reason="回滚到 %s" % toBaselineId,
                                          tenantId=tenant, recordChange=False)
                    log.append(tenantId=tenant, actor=actor, action="rollback_delete",
                               targetType="rule", targetId=currentId,
                               beforeJson=currentRule or {}, afterJson={},
                               reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
            for ruleId, spec in snapRules.items():
                current = self._engine.rule(ruleId, tenantId=tenant)
                if current is None or current.get("body") != spec.get("body"):
                    self._engine.registerRule(
                        ruleId, spec["head_predicate"],
                        self._engine.toAuthoringBody(spec.get("body") or []),
                        headSubjectVar=spec.get("head_subject_var", "X"),
                        enabled=spec.get("enabled", True),
                        version=spec.get("version", "v1"),
                        headObjectConst=spec.get("head_object_const", ""),
                        shape=spec.get("shape", ""),
                        materialization=spec.get("materialization", "observe"),
                        tenantId=tenant, recordChange=False)
                    log.append(tenantId=tenant, actor=actor, action="rollback_restore",
                               targetType="rule", targetId=ruleId,
                               beforeJson=current or {}, afterJson=spec,
                               reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
                    restored["rules"] += 1

            snapShapes = {s["shape_id"]: s for s in (snapshot.get("shapes") or [])}
            for currentId in [s["shape_id"] for s in shapesRegistry.list(tenantId=tenant)]:
                if currentId not in snapShapes:
                    currentShape = shapesRegistry.get(currentId, tenantId=tenant)
                    shapesRegistry.delete(currentId, tenantId=tenant, recordChange=False)
                    log.append(tenantId=tenant, actor=actor, action="rollback_delete",
                               targetType="shape", targetId=currentId,
                               beforeJson=currentShape or {}, afterJson={},
                               reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
            for shapeId, spec in snapShapes.items():
                current = shapesRegistry.get(shapeId, tenantId=tenant)
                if current is None or current.get("constraint") != spec.get("constraint"):
                    shapesRegistry.register(
                        tenantId=tenant, shapeId=shapeId,
                        targetKind=spec.get("target_kind", "relation"),
                        targetTermId=spec.get("target_term_id", ""),
                        pathJson=spec.get("path"), constraintKind=spec.get("constraint_kind"),
                        constraintJson=spec.get("constraint"), severity=spec.get("severity"),
                        message=spec.get("message", ""), enabled=spec.get("enabled", True),
                        version=spec.get("version", "v1"), recordChange=False)
                    log.append(tenantId=tenant, actor=actor, action="rollback_restore",
                               targetType="shape", targetId=shapeId,
                               beforeJson=current or {}, afterJson=spec,
                               reason="回滚到 %s" % toBaselineId, baselineId=toBaselineId)
                    restored["shapes"] += 1

            self._engine.ensureAutoRules(tenantId=tenant, recordChange=False)
            self._engine.fireAll(tenantId=tenant)
        # C5：回滚后图面已变，社区增量维护照走（fail-soft）
        result = {"accepted": not failures, "baselineId": toBaselineId, "restored": restored,
                  "communities": self._refreshCommunities("", tenant)}
        if failures:
            result["failures"] = failures
        return result


class _CheckGateAdmission:
    """真实咽喉的拒绝记账包装；候选与推导共用同一写入口。"""

    def __init__(self, store: Any, notes: List[str]) -> None:
        from ..foundation.admission import productionAdmissionGate

        self._gate = productionAdmissionGate(store, toolVersion="ontology_check_gate")
        self._notes = notes

    def admit(self, request: Any, **kwargs: Any) -> Any:
        try:
            return self._gate.admit(request, **kwargs)
        except ValueError as exc:
            kind = "推导注入" if getattr(request, "activityKind", "") == "derive" else "候选注入"
            self._notes.append("%s被拒（%s %s %s）：%s"
                               % (kind, getattr(request, "subjectLabel", ""),
                                  getattr(request, "predicateTermId", ""),
                                  getattr(request, "objectTerm", ""), exc))
            raise


def _postStateViolations(store: Any, agentId: str,
                         tenantId: str) -> List[Dict[str, Any]]:
    """按当前唯一事实窗口复验整域 triple，返回带事实定位的 violation。"""
    from ..foundation.admission import AdmissionRequest
    from .shapes import ShapeRegistry

    registry = OntologyTermRegistry(store)
    report = OntologyValidationReport(registry, shapes=ShapeRegistry(store))
    rows: List[Dict[str, Any]] = []
    for fact in store.factsBitemporal(agentId=agentId, tenantId=tenantId):
        request = AdmissionRequest(
            agentId=agentId, tenantId=tenantId,
            subjectLabel=str(fact.get("canonical_label") or ""),
            predicateTermId=str(fact.get("predicate_term_id") or ""),
            objectTerm=str(fact.get("object_term") or ""),
            qualifier=dict(fact.get("qualifier") or {}),
            recordKind="triple", evidenceText="", assertions=[])
        for finding in report.findings(request, str(fact.get("subject_key") or "")):
            if finding.get("kind") != "violation":
                continue
            rows.append({
                "fact_id": str(fact.get("fact_id") or ""),
                "subject_key": str(fact.get("subject_key") or ""),
                "predicate_term_id": str(fact.get("predicate_term_id") or ""),
                "object_term": str(fact.get("object_term") or ""),
                "finding": finding,
            })
    return rows


def _violationKey(row: Dict[str, Any]) -> tuple:
    finding = row["finding"]
    return (row["fact_id"], row["subject_key"], row["predicate_term_id"],
            row["object_term"], str(finding.get("rule") or ""),
            str(finding.get("term_id") or ""), str(finding.get("message") or ""))


#: AJ-1（主文档 §5.1）：门禁外部任务判据的合法模式（与仓内 off|shadow|enforce 单源口径一致）。
GATE_FITNESS_MODES = ("off", "shadow", "enforce")
#: 首期默认评估集＝规则/推导/双时态 CQ 子集（O1 独立 oracle 可测、零付费模型）。
#: 调用方可用 `fitnessCqIds` 传 held-out 子集，不把已见失败集当唯一判据。
GATE_FITNESS_DEFAULT_CQ_IDS = ("CQ-01", "CQ-02", "CQ-03", "CQ-05", "CQ-10")


def _normalizeGateFitnessPayload(payload: Any) -> tuple:
    """evaluator 返回归一：接受 `{metric: score}` 或 `{"scores": {...}}` 两形。"""
    if not isinstance(payload, dict):
        raise ValueError("fitnessEvaluator 必须返回 dict，收到 %r"
                         % type(payload).__name__)
    if isinstance(payload.get("scores"), dict):
        rawScores = payload["scores"]
        meta = payload
    else:
        rawScores = payload
        meta = {}
    scores: Dict[str, Optional[float]] = {}
    for key, value in rawScores.items():
        if value is None:
            scores[str(key)] = None
            continue
        if isinstance(value, bool):
            raise ValueError("fitness score 不能是布尔值（%r）" % key)
        try:
            scores[str(key)] = round(float(value), 4)
        except (TypeError, ValueError) as exc:
            raise ValueError("fitness score 非数值（%r=%r）" % (key, value)) from exc
    return scores, meta


def _buildCqAccuracyGateEvaluator(cqIds: Sequence[str], predicate: str):
    """默认评估器：O1 CQ 正确率 oracle（只跑选定子集、同 predicate）。"""
    def _evaluate(armStore: Any, armEngine: Any, agentId: str,
                  tenantId: str) -> Dict[str, Any]:
        from neurova.benchmark.cq_accuracy import evaluateCqAccuracy

        reports = evaluateCqAccuracy(
            armStore, armEngine, agentId=agentId, tenantId=tenantId,
            predicate=predicate, cqIds=list(cqIds))
        byId = {str(report.get("cqId") or ""): report for report in reports}
        scores: Dict[str, Optional[float]] = {}
        for cqId in cqIds:
            report = byId.get(cqId) or {}
            measured = (str(report.get("accuracyState") or "") == "measured"
                        and report.get("accuracy") is not None)
            scores[cqId] = float(report["accuracy"]) if measured else None
        return {"scores": scores, "evaluator": "cq-accuracy-oracle-v1",
                "evaluationSet": sorted(cqIds), "predicate": predicate}
    return _evaluate


def _compareGateFitness(baselineScores: Dict[str, Optional[float]],
                        draftScores: Dict[str, Optional[float]]) -> Dict[str, Any]:
    """配对比较两臂分数：退化＝基线有测量且草稿缺失或更低；只此一态判 regress。"""
    items: List[Dict[str, Any]] = []
    for cqId in sorted(set(baselineScores) | set(draftScores)):
        baselineValue = baselineScores.get(cqId)
        draftValue = draftScores.get(cqId)
        delta = None
        if baselineValue is not None and draftValue is not None:
            delta = round(float(draftValue) - float(baselineValue), 4)
        if baselineValue is None and draftValue is None:
            status = "unmeasured"
        elif baselineValue is not None and draftValue is None:
            status = "regressed"
        elif baselineValue is not None and draftValue < baselineValue:
            status = "regressed"
        elif baselineValue is None and draftValue is not None:
            status = "newly_measured"
        elif draftValue > baselineValue:
            status = "improved"
        else:
            status = "unchanged"
        items.append({"cqId": cqId, "baselineAccuracy": baselineValue,
                      "draftAccuracy": draftValue, "delta": delta,
                      "status": status})
    summary = {
        "compared": sum(1 for item in items if item["delta"] is not None),
        "improved": sum(1 for item in items if item["status"] == "improved"),
        "regressed": sum(1 for item in items if item["status"] == "regressed"),
        "newlyMeasured": sum(1 for item in items if item["status"] == "newly_measured"),
        "unchanged": sum(1 for item in items if item["status"] == "unchanged"),
        "unmeasured": sum(1 for item in items if item["status"] == "unmeasured"),
    }
    return {"verdict": "regress" if summary["regressed"] else "pass",
            "items": items, "summary": summary}


def checkGate(store: Any, agentId: str, tenantId: str,
              termUpserts: Optional[List[Dict[str, Any]]] = None,
              ruleRegistrations: Optional[List[Dict[str, Any]]] = None,
              factCandidates: Optional[List[Dict[str, Any]]] = None,
              workDir: Optional[str] = None,
              fitnessMode: str = "off",
              fitnessCqIds: Optional[Sequence[str]] = None,
              fitnessEvaluator: Optional[Callable[..., Dict[str, Any]]] = None,
              evidenceMode: str = "shadow",
              ) -> Dict[str, Any]:
    """三臂对照门禁（对照研究 P1-1，2026-11-19）：候选上线前在克隆副本里先演。

    - 臂1 baseline：现库对候选事实 dry-run（零成本）；
    - 臂2 draft：副本内应用术语/规则假设 → 候选 dry-run → 注入候选事实 →
      引擎到不动点（与 simulation 同法：副本零回写，假设经同一咽喉）；
    - 臂3 replay：臂1 同参重放——确定性校验下两臂必须逐条一致，漂移即
      「环境不稳定」，门禁结果不可信，直接 fail。

    gate 判定（诚实、可复算）：任一候选「基线 pass、草稿 violation」的倒退
    即 fail（新假设制造了违规）；候选或推导写入被咽喉拒绝即 fail；候选注入、
    推导到不动点后按同一验证器复验 post-state，仅新增 violation 才 fail，
    存量违规不连坐。只读：生产库零写入（副本即删）；不落台账（门禁是审批
    辅助，结论随审批流记录）。

    AJ-1 外部任务判据（可选，默认 off）：`fitnessMode` 三态——off 旁路；
    shadow 在现库与克隆副本上跑同一 evaluator（默认 O1 CQ 正确率 oracle，
    只跑 `fitnessCqIds` 子集），回执附 baseline/draft 分数、逐 CQ delta 与
    verdict，但不改门禁判定；enforce 下任一 CQ 从有测量退化为更低/失测即
    fail（记为 fitness regressed）。评估只读两臂，不落生产表。

    AJ-3 schema 编辑证据（可选，默认 shadow）：`evidenceMode` 三态——off
    旁路；shadow 回执附 `evidence` 报告但不改门禁判定；enforce 下缺
    rationale/evidenceRefs 或引用不存在即 fail（记为 evidence fail）。
    """
    import os
    import sqlite3
    import tempfile

    from ..foundation.knowledge_facts import KnowledgeFactStore

    tenant = str(tenantId or "default")
    agent = str(agentId or "default")
    termUpserts = list(termUpserts or [])
    ruleRegistrations = list(ruleRegistrations or [])
    factCandidates = list(factCandidates or [])
    mode = str(fitnessMode or "off").strip().lower()
    if mode not in GATE_FITNESS_MODES:
        raise ValueError("fitnessMode 仅允许 %s，收到 %r"
                         % (" / ".join(GATE_FITNESS_MODES), fitnessMode))
    customCqIds = [str(cqId).strip() for cqId in (fitnessCqIds or [])
                   if str(cqId).strip()]
    wantedCqIds = tuple(customCqIds) or GATE_FITNESS_DEFAULT_CQ_IDS
    gateEvaluator: Optional[Callable[..., Dict[str, Any]]] = None
    evaluatorName = "custom"
    evaluationSetId = "custom-cq-subset" if customCqIds else "rule-cq-oracle-v1"
    if mode != "off":
        if fitnessEvaluator is not None:
            gateEvaluator = fitnessEvaluator
            evaluatorName = str(getattr(fitnessEvaluator, "__name__", "custom"))
        else:
            from neurova.benchmark.cq_accuracy import resolveTransitivePredicate
            predicate = resolveTransitivePredicate(store, agentId=agent,
                                                    tenantId=tenant)
            gateEvaluator = _buildCqAccuracyGateEvaluator(wantedCqIds, predicate)
            evaluatorName = "cq-accuracy-oracle-v1"

    evidenceModeNorm = str(evidenceMode or "shadow").strip().lower()
    if evidenceModeNorm not in SCHEMA_EVIDENCE_MODES:
        raise ValueError("evidenceMode 仅允许 %s，收到 %r"
                         % (" / ".join(SCHEMA_EVIDENCE_MODES), evidenceMode))
    evidenceReport: Optional[Dict[str, Any]] = None
    if evidenceModeNorm != "off":
        evidenceEntries = [
            {**spec, "targetType": "term",
             "targetId": str(spec.get("termId") or "").strip()}
            for spec in termUpserts
        ] + [
            {**spec, "targetType": "rule",
             "targetId": str(spec.get("ruleId") or "").strip()}
            for spec in ruleRegistrations
        ]
        evidenceReport = validateSchemaEditEvidence(
            store, tenant, evidenceEntries)
        evidenceReport["mode"] = evidenceModeNorm

    def _arm(target: Any) -> Dict[str, Any]:
        rows = dryRunFactCandidates(target, agent, tenant, factCandidates)
        return {"rows": len(rows),
                "violations": sum(1 for r in rows if r["verdict"] == "violation"),
                "verdicts": [r["verdict"] for r in rows]}

    baseline = _arm(store)
    replay = _arm(store)  # 臂3：同参重放（确定性对照）
    baselineState = _postStateViolations(store, agent, tenant)
    reasons: List[str] = []
    if baseline["verdicts"] != replay["verdicts"]:
        reasons.append("replay drifted：基线臂与重放臂结论不一致——环境不稳定，门禁结果不可信")

    draft: Dict[str, Any] = {"rows": 0, "violations": 0, "verdicts": []}
    shifts: Dict[str, Any] = {"added": 0, "removed": 0, "affected_subjects": [],
                              "notes": []}
    fitness: Optional[Dict[str, Any]] = None
    injectionNotes: List[str] = []
    workDirCreated = False
    copyPath = ""
    copyStore: Any = None
    try:
        if workDir is None:
            workDir = tempfile.mkdtemp(prefix="kb_gate_")
            workDirCreated = True
        baseName = os.path.basename(str(getattr(store, "_db_path", "") or "kb"))
        copyPath = os.path.join(workDir, "%s-gate-%s.db" % (baseName, uuid.uuid4().hex[:8]))
        copyConn = sqlite3.connect(copyPath)
        try:
            with store._lock:
                sourcePath = str(getattr(store, "_db_path", "") or "")
                if sourcePath and sourcePath != ":memory:":
                    # 独立只读连接取已提交快照：不提交调用方未决事务，也不在锁外备份
                    sourceConn = sqlite3.connect(sourcePath)
                    try:
                        sourceConn.backup(copyConn)
                    finally:
                        sourceConn.close()
                else:
                    store._conn.backup(copyConn)
        finally:
            copyConn.close()
        copyStore = KnowledgeFactStore(copyPath)
        before = _factSnapshot(copyStore, agent, tenant)
        # 术语/规则假设先应用进副本（机器候选只进副本，不进生产）
        copyRegistry = OntologyTermRegistry(copyStore)
        for spec in termUpserts:
            copyRegistry.declarePartial(str(spec.get("termId") or "").strip(),
                                        str(spec.get("kind") or "").strip(),
                                        dict(spec), tenantId=tenant, recordChange=False)
        copyEngine = ForwardChainingEngine(
            copyStore,
            gateFactory=lambda target: _CheckGateAdmission(target, injectionNotes))
        for spec in ruleRegistrations:
            copyEngine.registerRule(
                str(spec.get("ruleId") or "").strip(),
                str(spec.get("headPredicate") or "").strip(),
                list(spec.get("body") or []),
                headSubjectVar=str(spec.get("headSubjectVar") or "X"),
                headObjectConst=str(spec.get("headObjectConst") or ""),
                materialization=str(spec.get("materialization") or "observe"),
                enabled=bool(spec.get("enabled", True)),
                version=str(spec.get("version") or "v1"), tenantId=tenant,
                recordChange=False)
        draft = _arm(copyStore)
        # 候选事实经同一咽喉注入副本（dispatch 自动点燃规则+函数引擎）
        from ..foundation.admission import AdmissionRequest

        gate = _CheckGateAdmission(copyStore, injectionNotes)
        for candidate in factCandidates:
            subject = str(candidate.get("subjectLabel") or "").strip()
            predicate = str(candidate.get("predicateTermId") or "").strip()
            obj = str(candidate.get("objectTerm") or "").strip()
            if not subject or not predicate or not obj:
                continue
            content = "%s %s %s" % (subject, predicate, obj)
            try:
                gate.admit(AdmissionRequest(
                    agentId=agent, tenantId=tenant,
                    subjectLabel=subject, predicateTermId=predicate,
                    objectTerm=obj, content=content,
                    assertions=[{"actorType": "pipeline",
                                 "actorId": "ontology_check_gate",
                                 "mediumRef": "check_gate",
                                 "statementText": content}],
                    activityKind="admit",
                    activityBasis="pipeline.checkGate（草稿臂候选注入）"))
            except ValueError:
                continue  # 拒绝已由 _CheckGateAdmission 记账，继续收集整批结果
        copyEngine.fireAll(agentId=agent, tenantId=tenant)
        draftState = _postStateViolations(copyStore, agent, tenant)
        after = _factSnapshot(copyStore, agent, tenant)
        addedKeys = set(after) - set(before)
        removedKeys = set(before) - set(after)
        shifts = {"added": len(addedKeys), "removed": len(removedKeys),
                  "affected_subjects": sorted({after[k]["subject_key"]
                                               for k in addedKeys}),
                  "notes": injectionNotes}
        if mode != "off" and gateEvaluator is not None:
            baselineEngine = ForwardChainingEngine(store)
            baselineScores, baselineMeta = _normalizeGateFitnessPayload(
                gateEvaluator(store, baselineEngine, agent, tenant))
            draftScores, draftMeta = _normalizeGateFitnessPayload(
                gateEvaluator(copyStore, copyEngine, agent, tenant))
            comparison = _compareGateFitness(baselineScores, draftScores)
            evaluationSet = (draftMeta.get("evaluationSet")
                             or baselineMeta.get("evaluationSet")
                             or sorted(set(baselineScores) | set(draftScores)))
            fitness = {
                "mode": mode,
                "enforced": mode == "enforce",
                "evaluator": str(baselineMeta.get("evaluator")
                                 or draftMeta.get("evaluator") or evaluatorName),
                "evaluationSetId": evaluationSetId,
                "evaluationSet": [str(item) for item in evaluationSet],
                "predicate": str(baselineMeta.get("predicate")
                                 or draftMeta.get("predicate") or ""),
                "baseline": baselineScores,
                "draft": draftScores,
                "items": comparison["items"],
                "summary": comparison["summary"],
                "verdict": comparison["verdict"],
            }
    finally:
        if copyStore is not None:
            copyStore.close()
        try:
            if copyPath and os.path.exists(copyPath):
                os.remove(copyPath)
            if workDirCreated and workDir and os.path.isdir(workDir) \
                    and not os.listdir(workDir):
                os.rmdir(workDir)
        except OSError as exc:  # noqa: BLE001 - 清理失败留名，不吞
            # 异常原文带内部临时路径，回给调用方就是路径泄露（CodeQL
            # py/stack-trace-exposure #722）；明细进服务端日志，响应只留类名+errno。
            logger.warning("checkGate 副本清理失败: %s", exc)
            reasons.append("副本清理失败：%s(errno=%r)"
                           % (type(exc).__name__, exc.errno))

    for index, (beforeVerdict, afterVerdict) in enumerate(
            zip(baseline["verdicts"], draft["verdicts"])):
        if beforeVerdict == "pass" and afterVerdict == "violation":
            reasons.append("candidate %d regressed：基线 pass、草稿 violation——"
                           "新假设制造违规" % index)
    reasons.extend(injectionNotes)
    baselineViolations = {_violationKey(row) for row in baselineState}
    for row in draftState:
        key = _violationKey(row)
        if key in baselineViolations:
            continue
        finding = row["finding"]
        reasons.append("post-state %s violation[%s] fact_id=%s：%s"
                       % (row["predicate_term_id"], finding.get("rule"),
                          row["fact_id"], finding.get("message")))
    if fitness is not None and mode == "enforce" \
            and fitness.get("verdict") == "regress":
        regressed = [item["cqId"] for item in fitness.get("items") or []
                     if item.get("status") == "regressed"]
        reasons.append("fitness regressed：候选导致任务判据退化（%s）"
                       % ", ".join(regressed or ["unknown"]))
    if evidenceReport is not None and evidenceModeNorm == "enforce" \
            and evidenceReport["verdict"] == "fail":
        reasons.append("evidence fail：候选 schema 编辑证据校验未通过（%d 项）"
                       % evidenceReport["summary"]["fail"])
    result = {"gate": "fail" if reasons else "pass", "reasons": reasons,
              "arms": {"baseline": baseline, "draft": draft, "replay": replay},
              "shifts": shifts}
    if evidenceReport is not None:
        result["evidence"] = evidenceReport
    if fitness is not None:
        result["fitness"] = fitness
    return result


def _factSnapshot(store: Any, agentId: str, tenantId: str) -> Dict[str, Dict[str, Any]]:
    """(agent, tenant) 域内事实快照（与 simulation._snapshot 同法；门禁私用）。"""
    from neurova.core.tenant_db import TenantConnection
    from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

    scope = TenantScope(str(tenantId or "default").strip() or "default")
    connection = TenantConnection(store.connection, scope=scope)
    sql = (
        "SELECT fact_id, subject_key, predicate_term_id, object_term, status"
        " FROM knowledge_facts WHERE " + tenantSqlPredicate()
        + " AND agent_id = :agentId AND record_kind != 'event'"
        " ORDER BY fact_id"
    )
    with store._lock:
        try:
            rows = connection.fetchAll(sql, {"agentId": agentId})
        finally:
            connection.close()
    return {str(r["fact_id"]): {"subject_key": str(r["subject_key"]),
                                "predicate_term_id": str(r["predicate_term_id"]),
                                "object_term": str(r["object_term"]),
                                "status": str(r["status"])} for r in rows}
