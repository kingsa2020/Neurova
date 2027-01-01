"""本体形状注册表（B10 L4，升级计划 §12.5）：SHACL 语义的完整性约束面。

与既有 6 项固定校验的关系（先比后合，教义第 7 条）：6 项收编为**内置 shape**，
求值只有一份——`evaluateForRequest` 把用户 shape 的判定结果追加进同一 findings 流；
用户 shape 与内置 shape 撞车（constraintKind 落在内置闭集）登记即拒，不复制第二套。

严重级三态：violation（violations() 收，写前阻断）/ warning（记账）/ info（遥测）。
形状 DSL 是 JSON 子集（in/pattern/minCount/maxCount/class/datatype），不引第三方 SHACL 引擎；
形状只判数据不触发推导，rule 只推导不做完整性校验（推理与校验分离）。

目标语义（与 export/shacl.py 逐项对齐）：
- relation：target_term_id 是谓词；in/pattern/datatype 看候选客体，minCount/maxCount
  统计该主体该谓词的当前事实数，class 看主体被断言类型。
- concept：target_term_id 是概念（含子类型）；path_json.predicate 必填；在主体匹配该
  概念（type_term_id 或 is_a 断言）时，对该路径谓词的现有值 + 候选求值（计数/值约束），
  class 仍看主体类型（与 SHACL NodeShape 的 sh:class 对齐）。
"""

from __future__ import annotations

import datetime
import json
import re
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from neurova.core.time_utils import nowIso as _now
from neurova.core.tenant_scope import tenant_sql_where

#: 内置 constraintKind 闭集：这些维度由 validation.py 的固定校验拥有，
#: 用户 shape 声明同名维度即撞车（单一事实源，教义第 6 条）。
BUILTIN_CONSTRAINT_KINDS = (
    "domain", "range", "parentConsistency", "disjoint", "cardinality", "requiredProps",
)

_SEVERITIES = ("violation", "warning", "info")

#: JSON DSL 支持的 constraintKind 闭集（B12 导出 SHACL shapes 时逐项映射）。
DSL_CONSTRAINT_KINDS = ("in", "pattern", "minCount", "maxCount", "class", "datatype")

#: datatype 闭集（与术语 datatype 五值及 OWL xsd 映射同源）。
DATATYPE_KINDS = ("text", "number", "boolean", "date", "url")
DATATYPE_XSD = {
    "text": "xsd:string",
    "number": "xsd:decimal",
    "boolean": "xsd:boolean",
    "date": "xsd:date",
    "url": "xsd:anyURI",
}
#: SHACL 投影里事实值统一带 @zh 语言标签（rdf:langString），sh:datatype 无法命中；
#: 导出用词法正则镜像 native 判定（SHACL 运行时的声明边界见形状语义规格）。
DATATYPE_PATTERNS = {
    "text": r"^[\s\S]*$",
    "number": r"^\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\s*$",
    "boolean": r"^(?i:true|false)$",
    "date": r"^\s*\d{4}-\d{2}-\d{2}\s*$",
    "url": r"^https?://[^\s/$.?#][^\s]*$",
}

_SCHEMA_V31_SHAPES = """
CREATE TABLE IF NOT EXISTS ontology_shapes (
    shape_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_term_id TEXT NOT NULL DEFAULT '',
    path_json TEXT NOT NULL DEFAULT '{}',
    constraint_kind TEXT NOT NULL,
    constraint_json TEXT NOT NULL DEFAULT '{}',
    severity TEXT NOT NULL DEFAULT 'violation',
    message TEXT NOT NULL DEFAULT '',
    enabled BOOLEAN NOT NULL DEFAULT 1,
    version TEXT NOT NULL DEFAULT 'v1',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, shape_id)
);
CREATE INDEX IF NOT EXISTS idx_shapes_target
    ON ontology_shapes(tenant_id, target_term_id, enabled);
"""


class ShapeRegistry:
    """`ontology_shapes` 的唯一读写面与求值入口。"""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._ensureTable()

    def _ensureTable(self) -> None:
        from ..foundation.foundation_schema import applyTo

        # 只加锁不套 `with conn`：迁移链自身按版本提交；已最新时纯读，
        # 不得提交调用方未决事务（checkGate/dry-run 只读路径）。
        with self._store._lock:
            applyTo(self._store._conn)

    def register(self, tenantId: str, shapeId: str, targetKind: str,
                 constraintKind: str, constraintJson: Dict[str, Any],
                 pathJson: Optional[Dict[str, Any]] = None,
                 targetTermId: str = "", severity: str = "violation",
                 message: str = "", enabled: bool = True,
                 version: str = "v1", *, actorId: str = "", reason: str = "",
                 changeAction: str = "", baselineId: str = "",
                 recordChange: bool = True) -> Dict[str, Any]:
        tenant = str(tenantId or "default")
        shapeId = str(shapeId or "").strip()
        constraintKind = str(constraintKind or "").strip()
        severity = str(severity or "violation")
        if not shapeId:
            raise ValueError("shape_id 不能为空")
        if targetKind not in ("relation", "concept"):
            raise ValueError("未知 target_kind %r（有效值: relation / concept）" % targetKind)
        if constraintKind in BUILTIN_CONSTRAINT_KINDS:
            raise ValueError(
                "shape %s 的 constraintKind %r 与内置校验撞车（单一事实源，教义第 6 条）；"
                "内置维度：%s" % (shapeId, constraintKind, " / ".join(BUILTIN_CONSTRAINT_KINDS)))
        if constraintKind not in DSL_CONSTRAINT_KINDS:
            raise ValueError(
                "未知 constraintKind %r（DSL 闭集: %s）"
                % (constraintKind, " / ".join(DSL_CONSTRAINT_KINDS)))
        if targetKind == "concept":
            pathPredicate = str((pathJson or {}).get("predicate") or "").strip()
            if not pathPredicate:
                raise ValueError("concept 形状必须提供 path.predicate（关系谓词）")
        if constraintKind == "datatype":
            datatype = str((constraintJson or {}).get("datatype") or "").strip()
            if datatype not in DATATYPE_KINDS:
                raise ValueError(
                    "未知 datatype %r（有效值: %s）"
                    % (datatype, " / ".join(DATATYPE_KINDS)))
        if severity not in _SEVERITIES:
            raise ValueError("未知 severity %r（有效值: %s）" % (severity, " / ".join(_SEVERITIES)))
        beforeShape = self.get(shapeId, tenantId=tenant)
        stamp = _now()
        with self._store._lock, self._store._conn:
            existClause, existParams = tenant_sql_where(tenant)
            existing = self._store._conn.execute(
                "SELECT created_at FROM ontology_shapes"
                " WHERE %s AND shape_id = ?" % existClause,
                (*existParams, shapeId)).fetchone()
            self._store._conn.execute(
                "INSERT OR REPLACE INTO ontology_shapes (tenant_id, shape_id, target_kind,"
                " target_term_id, path_json, constraint_kind, constraint_json, severity,"
                " message, enabled, version, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tenant, shapeId, str(targetKind), str(targetTermId or ""),
                 json.dumps(pathJson or {}, ensure_ascii=False), constraintKind,
                 json.dumps(constraintJson or {}, ensure_ascii=False), severity,
                 str(message or ""), 1 if enabled else 0, str(version or "v1"),
                 existing["created_at"] if existing else stamp, stamp),
            )
        afterShape = self.get(shapeId, tenantId=tenant) or {}
        if recordChange:
            from .change_log import recordOntologyChange

            recordOntologyChange(
                self._store, tenantId=tenant, actor=str(actorId or ""),
                action=str(changeAction or ("update" if beforeShape else "create")),
                targetType="shape", targetId=shapeId,
                before=beforeShape or {}, after=afterShape,
                reason=str(reason or ""), baselineId=str(baselineId or ""))
        return afterShape

    def list(self, tenantId: str = "default", enabledOnly: bool = False) -> List[Dict[str, Any]]:
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        clauses = [tenantSqlPredicate()]
        if enabledOnly:
            clauses.append("enabled = 1")
        sql = (
            "SELECT * FROM ontology_shapes WHERE " + " AND ".join(clauses)
            + " ORDER BY shape_id"
        )
        with self._store._lock:
            try:
                rows = connection.fetchAll(sql)
            finally:
                connection.close()
        return [self._hydrate(r) for r in rows]

    def get(self, shapeId: str, tenantId: str = "default") -> Optional[Dict[str, Any]]:
        from neurova.core.tenant_db import TenantConnection
        from neurova.core.tenant_scope import TenantScope, tenantSqlPredicate

        scope = TenantScope(str(tenantId or "default").strip() or "default")
        connection = TenantConnection(self._store.connection, scope=scope)
        sql = (
            "SELECT * FROM ontology_shapes"
            " WHERE " + tenantSqlPredicate() + " AND shape_id = :shapeId"
        )
        with self._store._lock:
            try:
                row = connection.fetchOne(sql, {"shapeId": str(shapeId or "")})
            finally:
                connection.close()
        return self._hydrate(row) if row else None

    def setEnabled(self, shapeId: str, enabled: bool, tenantId: str = "default",
                   *, actorId: str = "", reason: str = "", changeAction: str = "",
                   baselineId: str = "", recordChange: bool = True) -> None:
        beforeShape = self.get(shapeId, tenantId=tenantId)
        with self._store._lock, self._store._conn:
            setClause, setParams = tenant_sql_where(str(tenantId or "default"))
            cursor = self._store._conn.execute(
                "UPDATE ontology_shapes SET enabled = ?, updated_at = ?"
                " WHERE %s AND shape_id = ?" % setClause,
                (1 if enabled else 0, _now(), *setParams, str(shapeId or "")))
            if cursor.rowcount == 0:
                raise LookupError("形状不存在: %s" % shapeId)
        if recordChange:
            from .change_log import recordOntologyChange

            recordOntologyChange(
                self._store, tenantId=str(tenantId or "default"),
                actor=str(actorId or ""),
                action=str(changeAction or "update"), targetType="shape",
                targetId=str(shapeId or ""), before=beforeShape or {},
                after=self.get(shapeId, tenantId=tenantId) or {},
                reason=str(reason or ""), baselineId=str(baselineId or ""))

    def delete(self, shapeId: str, tenantId: str = "default", *,
               actorId: str = "", reason: str = "", changeAction: str = "",
               baselineId: str = "", recordChange: bool = True) -> None:
        beforeShape = self.get(shapeId, tenantId=tenantId)
        with self._store._lock, self._store._conn:
            delClause, delParams = tenant_sql_where(str(tenantId or "default"))
            cursor = self._store._conn.execute(
                "DELETE FROM ontology_shapes WHERE %s AND shape_id = ?" % delClause,
                (*delParams, str(shapeId or "")))
            if cursor.rowcount == 0:
                raise LookupError("形状不存在: %s" % shapeId)
        if recordChange:
            from .change_log import recordOntologyChange

            recordOntologyChange(
                self._store, tenantId=str(tenantId or "default"),
                actor=str(actorId or ""), action=str(changeAction or "delete"),
                targetType="shape", targetId=str(shapeId or ""),
                before=beforeShape or {}, after={}, reason=str(reason or ""),
                baselineId=str(baselineId or ""))

    @staticmethod
    def _hydrate(row) -> Dict[str, Any]:
        d = dict(row)
        d["path"] = json.loads(d.pop("path_json") or "{}")
        d["constraint"] = json.loads(d.pop("constraint_json") or "{}")
        d["enabled"] = bool(d.get("enabled"))
        return d

    # ── 求值 ──────────────────────────────────────────────────

    def evaluateForRequest(self, request: Any, subjectKey: str,
                           registry: Any) -> List[Dict[str, Any]]:
        """用户 shape 的 findings（与内置校验同一 findings 流，同定位串形状）。

        逐 shape 独立判定：一个 shape 炸了按声明严重级生成 finding，不影响其余 shape 与内置校验。
        relation 形状按谓词匹配；concept 形状按主体被断言类型匹配 + path.predicate 求值。
        """
        tenantId = str(getattr(request, "tenantId", "") or "default")
        out: List[Dict[str, Any]] = []
        for shape in self.list(tenantId=tenantId, enabledOnly=True):
            try:
                finding = self._evaluateShape(shape, request, subjectKey, registry)
            except Exception as exc:  # noqa: BLE001 - 单 shape 失败按声明严重级记账
                out.append({"kind": shape["severity"], "rule": "shape:" + shape["shape_id"],
                            "message": "形状求值异常 %s" % exc,
                            "term_id": str(getattr(request, "predicateTermId", "") or ""),
                            "subject_key": subjectKey})
                continue
            if finding is not None:
                out.append(finding)
        return out

    @staticmethod
    def _finding(shape: Dict[str, Any], termId: str, subjectKey: str,
                 message: Optional[str] = None) -> Dict[str, Any]:
        return {"kind": shape["severity"], "rule": "shape:" + shape["shape_id"],
                "message": message or shape["message"] or ("形状 %s 未满足" % shape["shape_id"]),
                "term_id": termId, "subject_key": subjectKey}

    @staticmethod
    def _valueMatchesDatatype(value: str, datatype: str) -> bool:
        text = str(value)
        if datatype == "text":
            return True
        if datatype == "number":
            try:
                return Decimal(text.strip()).is_finite()
            except (InvalidOperation, ValueError):
                return False
        if datatype == "boolean":
            return text.strip().lower() in ("true", "false")
        if datatype == "date":
            try:
                datetime.date.fromisoformat(text.strip())
                return True
            except ValueError:
                return False
        if datatype == "url":
            parsed = urlparse(text.strip())
            return parsed.scheme in ("http", "https") and bool(parsed.netloc)
        return False

    def _subjectTypes(self, registry: Any, agentId: str, subjectKey: str,
                      tenantId: str) -> List[str]:
        if not subjectKey:
            return []
        return registry.assertedTypesOf(agentId, subjectKey, tenantId=tenantId)

    def _evaluateShape(self, shape: Dict[str, Any], request: Any, subjectKey: str,
                       registry: Any) -> Optional[Dict[str, Any]]:
        tenantId = str(getattr(request, "tenantId", "") or "default")
        predicate = str(getattr(request, "predicateTermId", "") or "")
        objectTerm = str(getattr(request, "objectTerm", "") or "")
        agentId = str(getattr(request, "agentId", "") or "")
        targetKind = str(shape.get("target_kind") or "")
        targetTerm = str(shape.get("target_term_id") or "")
        conceptScope = targetKind == "concept"
        if targetKind == "relation":
            if targetTerm != predicate:
                return None
            pathPredicate = predicate
        elif conceptScope:
            subjectTypes = self._subjectTypes(registry, agentId, subjectKey, tenantId)
            if not subjectTypes:
                return None
            if not any(registry.matchesDomain(t, [targetTerm], tenantId=tenantId)
                       for t in subjectTypes):
                return None
            path = shape.get("path") or {}
            pathPredicate = str(path.get("predicate") or "").strip()
            if not pathPredicate:
                return self._finding(
                    shape, targetTerm, subjectKey,
                    "形状配置无效: concept 形状缺少 path.predicate")
        else:
            return None

        kind = shape["constraint_kind"]
        constraint = shape["constraint"] or {}
        termId = pathPredicate if conceptScope else predicate

        if kind == "class":
            classTerm = str(constraint.get("class") or "")
            if not classTerm:
                return None
            types = self._subjectTypes(registry, agentId, subjectKey, tenantId)
            if subjectKey and types and \
                    not any(registry.matchesDomain(t, [classTerm], tenantId=tenantId)
                            for t in types):
                return self._finding(shape, termId, subjectKey)
            return None

        facts = (registry.activeFactsForPredicate(
            agentId, subjectKey, pathPredicate, tenantId=tenantId)
            if subjectKey else [])
        candidateApplies = (not conceptScope) or predicate == pathPredicate
        if kind in ("minCount", "maxCount"):
            limit = int(constraint.get(kind) or 0)
            if candidateApplies:
                others = [f for f in facts
                          if str(f.get("object_term")) != objectTerm]
                count = len(others) + 1
            else:
                count = len(facts)
            if kind == "minCount" and count < limit:
                return self._finding(shape, termId, subjectKey)
            if kind == "maxCount" and count > limit:
                return self._finding(shape, termId, subjectKey)
            return None

        if kind not in ("in", "pattern", "datatype"):
            return None
        values = [objectTerm] if not conceptScope else [
            str(f.get("object_term") or "") for f in facts]
        if conceptScope and candidateApplies:
            values.append(objectTerm)
        if kind == "in":
            allowed = [str(v) for v in constraint.get("values") or []]
            passValue = lambda v: v in allowed  # noqa: E731
        elif kind == "pattern":
            pattern = str(constraint.get("pattern") or "")
            passValue = (lambda v: True) if not pattern else \
                (lambda v: re.match(pattern, v) is not None)  # noqa: E731
        else:
            datatype = str(constraint.get("datatype") or "").strip()
            passValue = lambda v: self._valueMatchesDatatype(v, datatype)  # noqa: E731
        if any(not passValue(value) for value in values):
            return self._finding(shape, termId, subjectKey)
        return None
