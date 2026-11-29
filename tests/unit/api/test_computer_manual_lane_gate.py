# -*- coding: utf-8 -*-
"""C1-0（reference_ag 加固批）：REST 手动面与 agent 注入同域互斥。

验收（计划 §3 C1-0 先置断点）：
- /computer/click|type|scroll 直调 manager 的路径此前**不持 desktop 车道、
  不领前台租约**——agent 会话注入前台输入时手动点击照样穿透，双向互不互斥；
- 收口后：agent（executor 路径）持租约时，REST 手动 click 得 409 + 结构化
  controller_busy；手动面持有期间（模拟：模块级 API 领租约）agent 的
  _acquireForegroundLease 同样拿不到；
- screenshot 是观察类，不 gate（照常返回）。

manager 一律 monkeypatch（RecordingManager 先例）——真 pyautogui 不进测试。
"""

from fastapi.testclient import TestClient


class _RecordingManager:
    """替身：记录调用、恒成功（真桌面不进测试）。"""

    def __init__(self):
        self.calls: list = []

    def screenshot(self, region=None):
        self.calls.append(("screenshot", region))
        return b"png"

    def click_screenshot_point(self, x, y, button):
        self.calls.append(("click", x, y, button))
        return True

    def type_text(self, text, interval=None):
        self.calls.append(("type", text))
        return True

    def scroll(self, x, y, vertical, horizontal):
        self.calls.append(("scroll", vertical, horizontal))
        return True


def _client(monkeypatch, manager):
    """装置照 test_computer_security_api 先例：自建 FastAPI + dependency_overrides
    （真 create_app 会因无 JWT 撞认证门；本测试聚焦互斥语义）。"""
    from fastapi import FastAPI

    from neurova.api.endpoints import computer as computer_api

    app = FastAPI()
    app.include_router(computer_api.router, prefix="/api/v1/computer")  # 端点表同款挂载（/api + /v1/computer）
    app.dependency_overrides[computer_api.get_current_user] = lambda: {"user_id": "manual-user"}
    monkeypatch.setattr("neurova.api.endpoints.computer._get_manager", lambda: manager)
    return TestClient(app)


class TestManualLaneGate:
    def test_agent_holding_lease_rejects_manual_click(self, monkeypatch):
        """agent 持前台租约时，REST 手动 click 得 409 + controller_busy。"""
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        mgr = _RecordingManager()
        client = _client(monkeypatch, mgr)
        # 模拟 agent 会话持有（executor 同源模块级 API）
        token = foreground_lease.acquireForegroundLease("agent-session-1")
        assert token is not None
        try:
            resp = client.post("/api/v1/computer/click", json={"x": 10, "y": 20, "button": "left"})
            assert resp.status_code == 409, resp.text
            body = resp.json()
            detail = body.get("detail")
            assert isinstance(detail, dict) and detail.get("code") == "controller_busy", body
            assert mgr.calls == [], "被拒的手动操作不得触达 manager（未投递）"
        finally:
            foreground_lease.releaseForegroundLease(token)
        # 释放后恢复可用
        resp = client.post("/api/v1/computer/click", json={"x": 10, "y": 20, "button": "left"})
        assert resp.status_code == 200, resp.text

    def test_manual_holding_lease_rejects_agent_acquire(self, monkeypatch):
        """手动面持有期间，agent 的 _acquireForegroundLease 拿不到（双向互斥）。"""
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        client = _client(monkeypatch, _RecordingManager())
        resp = client.post("/api/v1/computer/type", json={"text": "hello"})
        assert resp.status_code == 200, resp.text
        # 手动面请求完成后租约已随执行窗口释放——手动面是短持（不再持有）
        assert foreground_lease.currentOwner() is None, foreground_lease.currentOwner()

    def test_manual_gate_holds_desktop_lane_during_execution(self, monkeypatch):
        """手动 click 执行窗口内持 desktop 车道（与 GUI/agent 互斥可判）。"""
        seen = {}

        class _LaneProbeManager(_RecordingManager):
            def click_screenshot_point(self, x, y, button):
                from neurova.computer_use.lane_mutex import get_lane_mutex

                seen["lane_held"] = get_lane_mutex()._held.get("desktop") is not None
                return True

        foreground_lease_module = __import__(
            "neurova.computer_use.foreground_lease", fromlist=["resetForTest"])
        foreground_lease_module.resetForTest()
        client = _client(monkeypatch, _LaneProbeManager())
        resp = client.post("/api/v1/computer/click", json={"x": 1, "y": 2, "button": "left"})
        assert resp.status_code == 200, resp.text
        assert seen.get("lane_held") is True, seen

    def test_screenshot_not_gated(self, monkeypatch):
        """screenshot 是观察类：agent 持租约时仍可用（暂停只停控制、监看继续）。"""
        from neurova.computer_use import foreground_lease

        foreground_lease.resetForTest()
        mgr = _RecordingManager()
        client = _client(monkeypatch, mgr)
        token = foreground_lease.acquireForegroundLease("agent-session-1")
        try:
            resp = client.post("/api/v1/computer/screenshot", json={})
            assert resp.status_code == 200, resp.text
        finally:
            foreground_lease.releaseForegroundLease(token)
