# -*- coding: utf-8 -*-
"""U6 推理账本：MIE 推理报告的唯一读写面（v65）。

只记推理报告（goal/result/operator/agent/tenant/时间），不写、不改任何事实：
事实写入仍只经 admission 咽喉。与 `derivation_ledger` 同库同租户作用域，
区别是它记的是"本轮推理看到了什么、缺什么、怎么归因"，供 replay/RSI 读取。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence

from neurova.core.time_utils import nowIso as _now
from neurova.core.tenant_scope import tenant_sql_where

_SCHEMA_V65_INFERENCES = """
CREATE TABLE IF NOT EXISTS inference_ledger (
    report_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL DEFAULT 'default',
    agent_id TEXT NOT NULL DEFAULT 'default',
    operator TEXT NOT NULL DEFAULT '',
    goal_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    PRIMARY KEY (tenant_id, report_id)
);
CREATE INDEX IF NOT EXISTS idx_inference_ledger_agent
    ON inference_ledger(tenant_id, agent_id, created_at);
"""


class InferenceLedger:
    """inference_ledger 的唯一读写面；SQL 与迁移 SQL 单源在本模块。"""

    def __init__(self, store: Any) -> None:
        self._store = store
        self._ensureTable()

    def _ensureTable(self) -> None:
        from ..foundation.foundation_schema import applyTo

        with self._store._lock, self._store._conn:
            applyTo(self._store._conn)

    def recordReport(
        self,
        *,
        operator: str,
        goal: Any,
        result: Any,
        agentId: str = "default",
        tenantId: str = "default",
        reportId: str = "",
    ) -> Dict[str, Any]:
        """追加一条推理报告；reportId 缺省生成 `inf_<12hex>`。"""
        reportId = str(reportId or "").strip() or "inf_%s" % uuid.uuid4().hex[:12]
        with self._store._lock, self._store._conn:
            self._store._conn.execute(
                "INSERT INTO inference_ledger"
                " (report_id, tenant_id, agent_id, operator, goal_json, result_json,"
                "  created_at) VALUES (?,?,?,?,?,?,?)",
                (reportId, str(tenantId or "default"), str(agentId or "default"),
                 str(operator or ""),
                 json.dumps(goal or {}, ensure_ascii=False, default=str),
                 json.dumps(result or {}, ensure_ascii=False, default=str),
                 _now()),
            )
        return self.get(reportId, tenantId=tenantId) or {}

    def get(self, reportId: str, tenantId: str = "default") -> Optional[Dict[str, Any]]:
        with self._store._lock:
            getClause, getParams = tenant_sql_where(str(tenantId or "default"))
            row = self._store._conn.execute(
                "SELECT * FROM inference_ledger WHERE %s AND report_id = ?"
                % getClause,
                (*getParams, str(reportId or "").strip()),
            ).fetchone()
        return self._hydrate(row) if row is not None else None

    def list(
        self, tenantId: str = "default", agentId: str = "", limit: int = 50
    ) -> List[Dict[str, Any]]:
        with self._store._lock:
            listClause, listParams = tenant_sql_where(str(tenantId or "default"))
            sql = "SELECT * FROM inference_ledger WHERE %s" % listClause
            params: List[Any] = list(listParams)
            agent = str(agentId or "").strip()
            if agent:
                sql += " AND agent_id = ?"
                params.append(agent)
            sql += " ORDER BY created_at DESC, report_id DESC LIMIT ?"
            params.append(max(1, int(limit)))
            rows = self._store._conn.execute(sql, params).fetchall()
        return [self._hydrate(row) for row in rows]

    def replayCounterfact(
        self,
        *,
        tenantId: str = "default",
        agentId: str = "",
        limit: int = 20,
        annotatedByGoal: Optional[Mapping[str, Sequence[str]]] = None,
    ) -> Dict[str, Any]:
        """回放已落账的反事实报告：按当前事实重算必要前提，报稳定/漂移。

        只读：`necessaryPremises` 不传 ledger，不追加新报告、不改事实。
        漂移表示账本记录与当前事实库不再一致（前提被撤/规则变更），
        供 RSI 以「预测误差/漂移下降」作 fitness 的读取面；没有标注时
        归因如实 `unevidenced`。
        """
        from neurova.benchmark.masked_reasoning import necessaryPremises

        rows = self.list(tenantId=tenantId, agentId=agentId,
                         limit=max(1, min(200, int(limit))))
        items: List[Dict[str, Any]] = []
        stable = drifted = replayed = 0
        for row in rows:
            operator = str(row.get("operator") or "")
            goal = row.get("goal") or {}
            result = row.get("result") or {}
            subject = str(goal.get("subject") or "")
            predicate = str(goal.get("predicate") or "")
            obj = str(goal.get("object") or "")
            checked = [str(value) for value in (result.get("checked") or [])
                       if str(value)]
            base = {
                "report_id": str(row.get("report_id") or ""),
                "goal": {"subject": subject, "predicate": predicate,
                         "object": obj},
            }
            if operator != "counterfact":
                items.append({**base, "status": "skipped",
                              "reason": "operator_not_counterfact"})
                continue
            if not subject or not predicate or not obj:
                items.append({**base, "status": "skipped",
                              "reason": "goal_incomplete"})
                continue
            if not checked:
                items.append({**base, "status": "skipped",
                              "reason": "no_checked_premises"})
                continue
            storedNecessary = {str(value) for value in
                               (result.get("necessary") or []) if str(value)}
            goalKey = "%s|%s|%s" % (subject, predicate, obj)
            annotations = (
                list((annotatedByGoal or {}).get(goalKey) or [])
                if annotatedByGoal is not None else None
            )
            replayedReport = necessaryPremises(
                self._store,
                {"subject": subject, "predicate": predicate, "object": obj},
                checked,
                tenantId=tenantId,
                agentId=str(row.get("agent_id") or "default"),
                annotated=annotations,
            )
            replayedNecessary = {
                str(value) for value in (replayedReport.get("necessary") or [])
                if str(value)
            }
            replayed += 1
            item = {
                **base,
                "storedNecessary": sorted(storedNecessary),
                "replayedNecessary": sorted(replayedNecessary),
                "added": sorted(replayedNecessary - storedNecessary),
                "removed": sorted(storedNecessary - replayedNecessary),
            }
            if not replayedReport.get("proved"):
                item["status"] = "drifted"
                item["reason"] = str(
                    replayedReport.get("reason") or "goal_not_proven")
                drifted += 1
            elif replayedNecessary == storedNecessary:
                item["status"] = "stable"
                stable += 1
            else:
                item["status"] = "drifted"
                item["reason"] = "necessary_set_changed"
                drifted += 1
            attribution = replayedReport.get("attribution") or {}
            if attribution.get("state") == "measured":
                item["attribution"] = attribution
            items.append(item)
        return {
            "reports": len(rows),
            "replayed": replayed,
            "stable": stable,
            "drifted": drifted,
            "skipped": len(rows) - replayed,
            "driftRate": round(drifted / replayed, 4) if replayed else None,
            "items": items,
        }

    @staticmethod
    def _hydrate(row: Any) -> Dict[str, Any]:
        record = dict(row)
        record["goal"] = json.loads(record.pop("goal_json") or "{}")
        record["result"] = json.loads(record.pop("result_json") or "{}")
        return record
