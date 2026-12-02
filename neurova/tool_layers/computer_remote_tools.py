# -*- coding: utf-8 -*-
"""远程桌面会话显式寻址工具（P1-2）：open/list/select/clear/close。

CUA 工具仍走同一 ContextVar（get_active_remote_desktop）；本族只负责把池会话
注册成显式 session_id 并切换绑定，支持一个 agent 轮流操作多台来宾桌面。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict

from neurova.computer_use import remote_sessions

class ComputerRemoteToolsMixin:
    def _remoteUser(self) -> str:
        try:
            user, _agent = self._agent_identity()
        except Exception:  # noqa: BLE001
            return ""
        return str(user or "")

    @staticmethod
    def _remoteError(exc: remote_sessions.RemoteSessionError) -> Dict[str, Any]:
        return {"success": False, "error": str(exc), "code": exc.code}

    async def _execute_computer_remote_open(self, params: Dict) -> Dict:
        user = self._remoteUser()
        try:
            # 池 claim 可能拉起来宾（沙箱/RDP），放线程池避免阻塞事件循环；
            # select 必须在当前任务上下文绑定，故回到主任务再做。
            info = await asyncio.to_thread(remote_sessions.openSession, user)
            remote_sessions.selectSession(info["session_id"], user)
        except remote_sessions.RemoteSessionError as exc:
            return self._remoteError(exc)
        except Exception as exc:  # noqa: BLE001
            return {"success": False, "error": f"远程会话创建失败: {exc}",
                    "code": "backend_error"}
        result = {"success": True, "selected": True, **info}
        await self._emit_computer_event("computer_remote_open", params, result)
        return result

    async def _execute_computer_remote_list(self, params: Dict) -> Dict:
        user = self._remoteUser()
        from neurova.computer_use import get_active_remote_desktop

        active = get_active_remote_desktop()
        result = {
            "success": True,
            "sessions": remote_sessions.listSessions(user),
            "active_session_id": str(getattr(active, "session_id", "") or ""),
        }
        await self._emit_computer_event("computer_remote_list", params, result)
        return result

    async def _execute_computer_remote_select(self, params: Dict) -> Dict:
        sessionId = str(params.get("session_id") or "").strip()
        if not sessionId:
            return {"success": False, "error": "缺少 session_id", "code": "missing_params"}
        try:
            info = remote_sessions.selectSession(sessionId, self._remoteUser())
        except remote_sessions.RemoteSessionError as exc:
            return self._remoteError(exc)
        result = {"success": True, "selected": True, **info}
        await self._emit_computer_event("computer_remote_select", params, result)
        return result

    async def _execute_computer_remote_clear(self, params: Dict) -> Dict:
        remote_sessions.clearBinding()
        result = {"success": True, "selected": False, "active_session_id": ""}
        await self._emit_computer_event("computer_remote_clear", params, result)
        return result

    async def _execute_computer_remote_close(self, params: Dict) -> Dict:
        sessionId = str(params.get("session_id") or "").strip()
        if not sessionId:
            return {"success": False, "error": "缺少 session_id", "code": "missing_params"}
        try:
            result = remote_sessions.closeSession(sessionId, self._remoteUser())
        except remote_sessions.RemoteSessionError as exc:
            return self._remoteError(exc)
        result = {"success": True, **result}
        await self._emit_computer_event("computer_remote_close", params, result)
        return result
