# -*- coding: utf-8 -*-
"""CUA 历史 / 失败记忆（P2）：读既有桌面审计台账，不新建记忆库（R6）。

QuickDesk 的 device profile/failure memory 在本仓映射为 **既有 desktop_audit 只读面**：
按当前用户/会话过滤近期动作，按工具+拒绝码聚合失败。不复制 SQLite、不引入第二套
设备档案；设备口径用 session_id/agent_id 表达。
"""

from __future__ import annotations

import asyncio
import json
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

    async def _execute_computer_status(self, params: Dict) -> Dict:
        """桌面控制态只读读面（J3）：暂停/租约/用户在场/前台授权/快慢模式读数。"""
        from neurova.auth.user_group_model import currentUserTenantId
        from neurova.computer_use import (
            delivery_policy,
            desktop_pause,
            foreground_lease,
            mode_resolver,
            verification_ledger,
        )

        user, _agent = self._identityForAudit()
        if not user:
            return {"success": False, "error": "缺少用户身份，拒绝读取控制态",
                    "code": "permission_required"}
        tenant = str(currentUserTenantId() or "")
        session = str(
            getattr(getattr(self, "_agent", None), "current_session_id", "") or ""
        )
        # A1：只读模式块（与 A2 可见性/A3 执行校验同一判定单源，不发起任何动作）
        try:
            modeBlock = mode_resolver.statusBlock(
                agent=getattr(self, "_agent", None),
                tenantId=tenant,
            )
        except Exception as exc:  # noqa: BLE001 - 模式读数失败不拖垮状态面，如实点名
            modeBlock = {
                "mode": "unknown", "reason": "mode_resolver_error",
                "error_type": type(exc).__name__,
            }
        # B2：轮级电脑任务状态只读块（与 computer_fast.result.state 同一 TurnComputerState）
        try:
            from neurova.computer_use import task_state as _task_state

            stateBlock = _task_state.stateSummary(tenant, session)
        except Exception as exc:  # noqa: BLE001 - 状态读数失败不拖垮状态面
            stateBlock = {
                "enabled": False, "error": "task_state_error",
                "error_type": type(exc).__name__,
            }
        # B5：能力驱动的实时流/语音 lane 读数（无实时能力自动回退 fast/slow）
        try:
            from neurova.computer_use import stream_lane as _stream_lane

            laneBlock = _stream_lane.resolveStreamLane(
                agent=getattr(self, "_agent", None)
            )
        except Exception as exc:  # noqa: BLE001 - 能力门失败按不可用回退
            laneBlock = {
                "available": False, "mode": "fallback",
                "reason": "lane_error", "error_type": type(exc).__name__,
                "fallback": "fast_slow",
            }
        try:
            from neurova.computer_use import realtime_providers as _realtime_providers
            from neurova.computer_use import realtime_session as _realtime_session

            if isinstance(laneBlock, dict):
                laneBlock = {
                    **laneBlock,
                    "contract": _realtime_session.REALTIME_CONTRACT,
                    "media_policy": _realtime_session.mediaPolicy(),
                    "network_policy": _realtime_providers.networkPolicySnapshot(),
                }
        except Exception:  # noqa: BLE001 - 契约元数据失败不拖垮状态面
            pass
        try:
            from neurova.computer_use import realtime_windows as _realtime_windows

            runtimeBlock = _realtime_windows.activeRuntimeSummary(tenant, session)
        except Exception as exc:  # noqa: BLE001 - 运行时状态读取失败不拖垮状态面
            runtimeBlock = {"error": type(exc).__name__}
        try:
            from neurova.computer_use import control_mode as _control_mode

            controlModeBlock = _control_mode.status(tenant, session)
        except Exception as exc:  # noqa: BLE001 - 模式读数失败不拖垮状态面
            controlModeBlock = {
                "mode": "unknown", "source": "error",
                "error_type": type(exc).__name__,
            }
        try:
            from neurova.computer_use.input_defaults import inputSpeedSnapshot

            inputSpeedBlock = inputSpeedSnapshot()
        except Exception as exc:  # noqa: BLE001 - 速度档读数失败如实点名
            inputSpeedBlock = {"speed": "unknown", "error": type(exc).__name__}
        try:
            from neurova.computer_use import native_hud as _native_hud
            from neurova.computer_use.scoped_state import SessionScope

            nativeHudBlock = _native_hud.nativeHudStatus(SessionScope(tenant, session))
        except Exception as exc:  # noqa: BLE001 - 原生 HUD 读数失败如实点名
            nativeHudBlock = {
                "enabled": False, "running": False,
                "reason": "status_error", "error_type": type(exc).__name__,
            }
        return {
            "success": True,
            "tenant_id": tenant,
            "session_id": session,
            "paused": desktop_pause.checkPaused(tenant, session),
            "paused_detail": desktop_pause.pausedDetail(tenant, session),
            "foreground_lease_owner": foreground_lease.currentOwner(),
            "presence": delivery_policy.status(tenant, session),
            "control_mode": controlModeBlock,
            "unverified_actions": verification_ledger.count(tenant, session),
            "unverified_recent": verification_ledger.listEntries(
                tenant, session, limit=5
            ),
            "computer_use_mode": modeBlock,
            "input_speed": inputSpeedBlock,
            "computer_state": stateBlock,
            "realtime_lane": laneBlock,
            "realtime_runtime": runtimeBlock,
            "native_hud": nativeHudBlock,
        }

    async def _execute_computer_probe(self, params: Dict) -> Dict:
        """B3：执行前只读探针（聚合能力四态/窗口/前台/可选目标匹配与具名 blockers）。

        只读、无副作用、不返回不可行结论；`include` 为封闭枚举子集选择输出段；
        `NEUROVA_CU_PROBE=off` 执行拒绝（工具面同时由 mode_exposure 隐藏）。
        """
        from neurova.computer_use import capability_state
        from neurova.computer_use import probe as _probe
        from neurova.computer_use import user_activity

        if not _probe.probeEnabled():
            from neurova.computer_use import action_result as _ar

            result = {
                "success": False,
                "error": "computer_probe 已关闭（NEUROVA_CU_PROBE=off）",
                "code": "unsupported_method",
            }
            _ar.attach(result, _ar.refused("global_input", "unsupported_method"))
            await self._emit_computer_event("computer_probe", params, result)
            return result
        app = str(params.get("app") or "").strip()
        windowTitle = str(params.get("window_title") or "").strip()
        targetText = str(params.get("target_text") or "").strip()
        includeList, includeErr = _probe.validateInclude(params.get("include"))
        if includeErr:
            result = {"success": False, "error": includeErr, "code": "missing_params"}
            await self._emit_computer_event("computer_probe", params, result)
            return result
        includeSet = set(includeList) if includeList is not None else (
            {"capabilities", "windows", "foreground"} | ({"matches"} if targetText else set())
        )

        manager = None
        try:
            from neurova.computer_use import get_computer_use_manager

            manager = get_computer_use_manager()
        except Exception:  # noqa: BLE001 - 能力轴探测自身会报 manager 不可用
            manager = None
        try:
            capabilities = await asyncio.to_thread(
                capability_state.probeAll, manager=manager
            )
        except Exception as exc:  # noqa: BLE001 - 探测抛错如实落四态，不崩工具
            capabilities = {
                axis: {
                    "state": capability_state.CAP_CONFIGURED_UNREACHABLE,
                    "owner": capability_state.OWNER_HOST,
                    "reason": f"probeAll 失败: {type(exc).__name__}: {exc}",
                }
                for axis in capability_state.CAPABILITY_NAMES
            }
        if not isinstance(capabilities, dict):
            capabilities = {}

        windowsAll: list = []
        windowsOk = False
        windowsError = ""
        try:
            winResult = await asyncio.to_thread(self._desktop_uia().list_windows, 100)
            if isinstance(winResult, dict) and winResult.get("success", False):
                windowsOk = True
                windowsAll = list(winResult.get("windows") or [])
            else:
                windowsError = str((winResult or {}).get("error") or "窗口枚举失败")
        except Exception as exc:  # noqa: BLE001 - 窗口枚举失败按具名 blocker 暴露
            windowsError = f"{type(exc).__name__}: {exc}"
        filtered = (
            _probe.compactWindows(windowsAll, app=app, windowTitle=windowTitle)
            if windowsOk else []
        )
        try:
            foregroundTitle = str(user_activity.foregroundWindowTitle() or "")
        except Exception:  # noqa: BLE001 - 前台标题不可读如实空
            foregroundTitle = ""
        foreground = _probe.foregroundFromWindows(windowsAll, foregroundTitle)

        targetMatches = None
        if targetText and "matches" in includeSet:
            methods: Dict[str, Any] = {}
            try:
                snapshot = await asyncio.to_thread(
                    self._desktop_uia().snapshot,
                    window_title=windowTitle or None,
                    max_nodes=300,
                    max_depth=20,
                )
                if isinstance(snapshot, dict) and snapshot.get("success"):
                    needle = targetText.casefold()
                    elements = snapshot.get("elements") or []
                    count = sum(
                        1 for element in elements
                        if needle in str((element or {}).get("name") or "").casefold()
                    )
                    methods["uia"] = {"ok": True, "count": count, "error": ""}
                else:
                    methods["uia"] = {
                        "ok": False,
                        "count": None,
                        "error": str((snapshot or {}).get("error") or "snapshot_failed"),
                    }
            except Exception as exc:  # noqa: BLE001 - 匹配方法失败如实标注
                methods["uia"] = {
                    "ok": False,
                    "count": None,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            try:
                if manager is None:
                    raise RuntimeError("manager_unavailable")
                png = await asyncio.to_thread(manager.screenshot)
                if not png:
                    raise RuntimeError("screenshot_failed")
                from neurova.computer_use import screen_ocr

                frame = await asyncio.to_thread(screen_ocr.recognizeScreen, png)
                matches = screen_ocr.findText(
                    list(frame.get("blocks") or []), targetText, limit=50
                )
                methods["ocr"] = {"ok": True, "count": len(matches), "error": ""}
            except Exception as exc:  # noqa: BLE001 - OCR 不可用如实标注
                code = str(getattr(exc, "code", "") or type(exc).__name__)
                methods["ocr"] = {
                    "ok": False,
                    "count": None,
                    "error": f"{code}: {exc}",
                }
            targetMatches = {
                "text": targetText,
                "methods": methods,
                "count": sum(
                    int(info.get("count") or 0)
                    for info in methods.values()
                    if isinstance(info, dict) and info.get("ok") is True
                ),
            }

        blockers = _probe.deriveBlockers(
            capabilities,
            windowsOk=windowsOk,
            windowsError=windowsError,
            windows=filtered,
            app=app,
            windowTitle=windowTitle,
            targetMatches=targetMatches,
        )
        result = {"success": True, "blockers": blockers}
        if "capabilities" in includeSet:
            result["capabilities"] = capabilities
        if "windows" in includeSet:
            result["windows"] = filtered
        if "foreground" in includeSet:
            result["foreground"] = foreground
        if targetMatches is not None:
            result["targetMatches"] = targetMatches
        result["scope"] = {
            "app": app,
            "window_title": windowTitle,
            "target_text": targetText,
            "include": sorted(includeSet),
        }
        await self._emit_computer_event("computer_probe", params, result)
        return result

    async def _execute_computer_action_status(self, params: Dict) -> Dict:
        """按 action_id / journal_id 查询持久工具账本的一条收据（只读）。

        结果未知后先核对此前账目，再决定重新观察或换路径；禁止换 action_id
        盲目重放（账本会拦，但状态查询让模型看见原因）。作用域沿用 journal
        键 `<user>:<session>`，跨用户查不到（不新建租户键，见 J1 决策）。
        """
        from neurova.computer_use.action_result import EFFECTS

        user, _agent = self._identityForAudit()
        if not user:
            return {
                "success": False,
                "error": "缺少用户身份，拒绝跨用户读取动作收据",
                "code": "permission_required",
            }
        actionId = str(params.get("action_id") or "").strip()
        rawJournalId = params.get("journal_id")
        if not actionId and rawJournalId is None:
            return {
                "success": False,
                "error": "缺少 action_id 或 journal_id",
                "code": "missing_params",
            }
        session = str(
            getattr(getattr(self, "_agent", None), "current_session_id", "") or ""
        )
        scope = f"{user}:{session}"
        try:
            from neurova.core.tool_call_journal import get_tool_call_journal

            journal = get_tool_call_journal()
            if rawJournalId is not None:
                try:
                    entry = journal.get_by_id(int(rawJournalId), scope)
                except (TypeError, ValueError):
                    return {
                        "success": False,
                        "error": "journal_id 须为整数",
                        "code": "missing_params",
                    }
            else:
                entry = journal.get_by_owner(scope, actionId)
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"动作收据查询失败: {exc}",
                    "code": "backend_error"}
        if entry is None:
            return {
                "success": True,
                "found": False,
                "action_id": actionId,
                "note": "未找到该动作收据（只读工具不记账/跨用户/已清理，"
                        "未找到不代表未执行）",
            }

        payload: Any = None
        if entry.result_json:
            try:
                payload = json.loads(entry.result_json)
            except Exception:  # noqa: BLE001 - 留档损坏如实回带
                payload = {"error": entry.error_class or "journal_corrupted"}
        actionResult = payload.get("action_result") if isinstance(payload, dict) else None
        effect = None
        if isinstance(actionResult, dict) and actionResult.get("effect") in EFFECTS:
            effect = actionResult["effect"]
        elif entry.status == "unknown":
            effect = "outcome_unknown"
        elif entry.status == "succeeded":
            effect = "unverifiable"  # 工具返回成功 ≠ 业务成功；不升 confirmed
        elif entry.status in ("failed", "cancelled"):
            effect = "refused"

        preview = ""
        truncated = False
        if payload is not None:
            try:
                from neurova.security.emit_masking import maskSensitiveText

                preview = maskSensitiveText(
                    json.dumps(payload, ensure_ascii=False, default=str)
                )
            except Exception:  # noqa: BLE001 - 打码失败退化为截断原文
                preview = json.dumps(payload, ensure_ascii=False, default=str)
            if len(preview) > 4000:
                preview = preview[:4000]
                truncated = True
        return {
            "success": True,
            "found": True,
            "journal_id": entry.id,
            "action_id": entry.owner,
            "tool": entry.tool_name,
            "status": entry.status,
            "effect": effect,
            "error_class": entry.error_class,
            "replay_count": entry.replay_count,
            "created_at": entry.created_at,
            "settled_at": entry.settled_at,
            "result_preview": preview,
            "result_truncated": truncated,
            "action_result": actionResult if isinstance(actionResult, dict) else None,
            "note": "账本状态只证明工具结果，不证明业务成功；未知态先观察，"
                    "勿换 action_id 重放",
        }
