# -*- coding: utf-8 -*-
"""P1-2：远程桌面会话显式寻址——注册表归属、绑定切换与工具面登记。

验收：
- open 从默认池 claim 并注册 session_id；select 把 manager 绑进 ContextVar，
  clear 解绑，close 释放回池；
- 归属：只允许同一 user 选择/关闭；无身份归 default；
- 未配置池时如实报 desktop_provider_not_configured；
- 五个工具名进注册面、COMPUTER_USE_TOOLS 与策略投影只读面。
"""

import asyncio

import pytest

from neurova.computer_use import get_active_remote_desktop
from neurova.computer_use import remote_sessions
from neurova.computer_use.session_pool import DesktopSession, DesktopSessionPool


class _Provider:
    def __init__(self):
        self.counter = 0
        self.destroyed = []

    def create(self, user_id):
        self.counter += 1
        return DesktopSession(
            session_id=f"sess-{self.counter}",
            base_url=f"http://guest/{self.counter}",
            token="tok",
            user_id=user_id,
        )

    def destroy(self, session):
        self.destroyed.append(session.session_id)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    remote_sessions.resetForTest()
    remote_sessions.clearBinding()
    provider = _Provider()
    pool = DesktopSessionPool(provider, max_sessions=4)
    monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool",
                        lambda: pool)
    yield provider, pool
    remote_sessions.resetForTest()
    remote_sessions.clearBinding()


class TestLifecycle:
    def test_open_select_clear_close(self):
        info = remote_sessions.openSession("alice")
        assert info["session_id"] == "sess-1"
        assert remote_sessions.listSessions("alice")[0]["session_id"] == "sess-1"

        remote_sessions.selectSession("sess-1", "alice")
        manager = get_active_remote_desktop()
        assert manager is not None and manager.session_id == "sess-1"

        remote_sessions.clearBinding()
        assert get_active_remote_desktop() is None

        remote_sessions.selectSession("sess-1", "alice")
        result = remote_sessions.closeSession("sess-1", "alice")
        assert result["closed"] is True
        assert get_active_remote_desktop() is None
        assert remote_sessions.listSessions("alice") == []

    def test_close_releases_to_pool(self, _clean):
        _provider, pool = _clean
        remote_sessions.openSession("alice")
        remote_sessions.closeSession("sess-1", "alice")
        reused = pool.claim("alice")
        assert reused.session_id == "sess-1"

    def test_owner_isolation(self):
        remote_sessions.openSession("alice")
        with pytest.raises(remote_sessions.RemoteSessionError) as exc:
            remote_sessions.selectSession("sess-1", "bob")
        assert exc.value.code == "permission_required"
        assert remote_sessions.listSessions("bob") == []
        with pytest.raises(remote_sessions.RemoteSessionError):
            remote_sessions.closeSession("sess-1", "bob")

    def test_unknown_session(self):
        with pytest.raises(remote_sessions.RemoteSessionError) as exc:
            remote_sessions.selectSession("nope", "alice")
        assert exc.value.code == "session_not_found"

    def test_no_pool_reports_code(self, monkeypatch):
        monkeypatch.setattr("neurova.computer_use.session_pool.get_default_desktop_pool",
                            lambda: None)
        with pytest.raises(remote_sessions.RemoteSessionError) as exc:
            remote_sessions.openSession("alice")
        assert exc.value.code == "desktop_provider_not_configured"


def _makeHarness(user="alice"):
    from neurova.tool_layers.computer_remote_tools import ComputerRemoteToolsMixin

    class Harness(ComputerRemoteToolsMixin):
        def _agent_identity(self):
            return user, "agent-1"

        async def _emit_computer_event(self, *args, **kwargs):
            return None

    return Harness()


class TestToolHandlers:
    def test_open_list_select_clear_close(self):
        harness = _makeHarness()

        async def flow():
            # 工具调用在同一 task 内 await：绑定必须跨调用可见（生产同形）
            opened = await harness._execute_computer_remote_open({})
            assert opened["success"] is True and opened["selected"] is True
            assert get_active_remote_desktop().session_id == "sess-1"

            listed = await harness._execute_computer_remote_list({})
            assert listed["active_session_id"] == "sess-1"
            assert [s["session_id"] for s in listed["sessions"]] == ["sess-1"]

            cleared = await harness._execute_computer_remote_clear({})
            assert cleared["selected"] is False
            assert get_active_remote_desktop() is None

            selected = await harness._execute_computer_remote_select(
                {"session_id": "sess-1"})
            assert selected["success"] is True
            assert get_active_remote_desktop().session_id == "sess-1"

            closed = await harness._execute_computer_remote_close(
                {"session_id": "sess-1"})
            assert closed["success"] is True and closed["closed"] is True
            assert get_active_remote_desktop() is None

        asyncio.run(flow())

    def test_missing_session_id(self):
        harness = _makeHarness()
        for handler in (harness._execute_computer_remote_select,
                        harness._execute_computer_remote_close):
            result = asyncio.run(handler({}))
            assert result["success"] is False
            assert result["code"] == "missing_params"

    def test_foreign_user_denied(self):
        asyncio.run(_makeHarness("alice")._execute_computer_remote_open({}))
        result = asyncio.run(
            _makeHarness("bob")._execute_computer_remote_select({"session_id": "sess-1"}))
        assert result["success"] is False
        assert result["code"] == "permission_required"


class TestRegistration:
    def test_tools_are_registered(self):
        from neurova.builtin_tools import get_registered_tool_names
        from neurova.tool_executor import COMPUTER_USE_TOOLS

        names = {
            "computer_remote_open",
            "computer_remote_list",
            "computer_remote_select",
            "computer_remote_clear",
            "computer_remote_close",
        }
        assert names <= set(get_registered_tool_names())
        assert names <= set(COMPUTER_USE_TOOLS)

    def test_read_only_projection(self):
        """§3.3-3 修复：仅 list 只读；open/select/clear/close 改写会话绑定，非只读。"""
        from neurova.computer_use import runtime_policy as rp

        assert "computer_remote_list" in rp.desktopReadOnlyTools()
        for name in ("computer_remote_open", "computer_remote_select",
                     "computer_remote_clear", "computer_remote_close"):
            assert name not in rp.desktopReadOnlyTools(), name
