# -*- coding: utf-8 -*-
"""CUA 历史 / 失败记忆（P2）：读既有桌面审计台账，不新建记忆库（R6）。

QuickDesk 的 device profile/failure memory 在本仓映射为 **既有 desktop_audit 只读面**：
按当前用户/会话过滤近期动作，按工具+拒绝码聚合失败。不复制 SQLite、不引入第二套
设备档案；设备口径用 session_id/agent_id 表达。
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)

_HISTORY_FIELDS = (
    "id", "ts", "user_id", "agent_id", "session_id", "tool_name", "success",
    "duration_ms", "effect", "route", "delivery", "refusal_code", "evidence",
    "target", "needs_human",
)


class ComputerInsightToolsMixin:
    def _auditStore(self):
        from neurova.security.desktop_audit import get_desktop_audit_store

        return get_desktop_audit_store()

    def _identityForAudit(self) -> tuple:
        try:
            user, agent = self._agent_identity()
        except Exception:  # noqa: BLE001
            return "", ""
        return str(user or ""), str(agent or "")

    async def _execute_computer_history(self, params: Dict) -> Dict:
        """查询当前用户近期的桌面动作审计（只读）。"""
        user, agent = self._identityForAudit()
        if not user:
            return {"success": False, "error": "缺少用户身份，拒绝跨用户读取桌面历史",
                    "code": "permission_required"}
        sinceSeconds = params.get("since_seconds")
        since = (time.time() - float(sinceSeconds)) if sinceSeconds is not None else None
        limit = max(1, min(int(params.get("limit") or 50), 200))
        try:
            rows = self._auditStore().query_actions(
                user=user,
                agent=params.get("agent_id") or None,
                session=params.get("session_id") or None,
                tool=params.get("tool") or None,
                success=(bool(params["success"]) if params.get("success") is not None else None),
                needs_human=(bool(params["needs_human"])
                             if params.get("needs_human") is not None else None),
                since=since,
                limit=limit,
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"桌面历史查询失败: {exc}",
                    "code": "backend_error"}
        actions = []
        for row in rows:
            item = {field: row.get(field) for field in _HISTORY_FIELDS if field in row}
            item["success"] = bool(row.get("success"))
            actions.append(item)
        return {
            "success": True,
            "count": len(actions),
            "actions": actions,
            "filters": {
                "user": user, "agent": agent,
                "session_id": params.get("session_id"),
                "tool": params.get("tool"),
            },
        }

    async def _execute_computer_failure_memory(self, params: Dict) -> Dict:
        """按工具+拒绝码聚合当前用户近期失败（读既有审计，不新建记忆库）。"""
        user, agent = self._identityForAudit()
        if not user:
            return {"success": False, "error": "缺少用户身份，拒绝跨用户读取失败记忆",
                    "code": "permission_required"}
        sinceSeconds = params.get("since_seconds")
        since = (time.time() - float(sinceSeconds)) if sinceSeconds is not None else None
        scanLimit = max(1, min(int(params.get("scan_limit") or 1000), 5000))
        try:
            rows = self._auditStore().query_actions(
                user=user,
                agent=params.get("agent_id") or None,
                session=params.get("session_id") or None,
                success=False,
                since=since,
                limit=scanLimit,
            )
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"失败记忆查询失败: {exc}",
                    "code": "backend_error"}
        grouped: Dict[tuple, Dict[str, Any]] = {}
        for row in rows:
            key = (
                str(row.get("tool_name") or ""),
                str(row.get("refusal_code") or ""),
                str(row.get("route") or ""),
            )
            entry = grouped.setdefault(key, {
                "tool": key[0], "refusal_code": key[1], "route": key[2],
                "count": 0, "last_ts": 0.0, "last_target": "", "last_effect": "",
            })
            entry["count"] += 1
            ts = float(row.get("ts") or 0.0)
            if ts >= entry["last_ts"]:
                entry["last_ts"] = ts
                entry["last_target"] = str(row.get("target") or "")
                entry["last_effect"] = str(row.get("effect") or "")
        patterns: List[Dict[str, Any]] = sorted(
            grouped.values(), key=lambda item: (item["count"], item["last_ts"]), reverse=True
        )
        limit = max(1, min(int(params.get("limit") or 20), 100))
        return {
            "success": True,
            "total_failures": len(rows),
            "patterns": patterns[:limit],
            "filters": {"user": user, "agent": agent,
                        "session_id": params.get("session_id")},
        }
