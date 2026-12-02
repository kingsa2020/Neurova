# -*- coding: utf-8 -*-
"""卡 B：surface（菜单/popover/对话框）作为一等观察目标。

- snapshot 附带同进程的 surface 清单（菜单/popover/对话框；不含普通窗口）；
- surface_hwnd 寻址：快照与后续语义动作落在同一 surface 会话上；
- wait_surface：UIA 轮询等 surface 出现（不做像素差分）。
"""

import pytest

from neurova.computer_use import desktop_uia
from tests.unit.computer_use.test_desktop_uia import FakeUIABackend


class FakeSurfaceBackend(FakeUIABackend):
    """在基础假后端上补 surface 清单与按 hwnd 解析。"""

    def __init__(self):
        super().__init__()
        self.surface_windows = {
            200: {
                "title": "文件", "rect": (0, 0, 200, 300), "pid": 4242, "hwnd": 200,
                "class_name": "#32768", "kind": "menu", "owned_by": 100,
                "_control": object(),
            },
            300: {
                "title": "另存为", "rect": (0, 0, 400, 300), "pid": 4242, "hwnd": 300,
                "class_name": "#32770", "kind": "dialog", "owned_by": 100,
                "_control": object(),
            },
            400: {
                "title": "别的应用菜单", "rect": (0, 0, 200, 300), "pid": 9999, "hwnd": 400,
                "class_name": "#32768", "kind": "menu", "owned_by": 401,
                "_control": object(),
            },
        }
        self.surface_script = []  # wait_surface 轮询脚本（每项是一轮 list_surfaces 结果）

    def get_window(self, window_title=None, surface_hwnd=None):
        if surface_hwnd is not None:
            return dict(self.surface_windows.get(int(surface_hwnd)) or {}) or None
        return super().get_window(window_title)

    def list_surfaces(self, pid=None, kind=None):
        rows = [
            dict(row) for row in self.surface_windows.values()
            if pid is None or int(row.get("pid") or 0) == int(pid)
        ]
        if kind and kind != "any":
            rows = [row for row in rows if row.get("kind") == kind]
        if kind == "any":
            rows = [row for row in rows if row.get("kind") != "window"]
        return rows

    def wait_script(self, rounds):
        self.surface_script = [list(r) for r in rounds]
        original = self.list_surfaces

        def scripted(pid=None, kind=None):
            if self.surface_script:
                rows = self.surface_script.pop(0)
                if kind and kind != "any":
                    rows = [row for row in rows if row.get("kind") == kind]
                if kind == "any":
                    rows = [row for row in rows if row.get("kind") != "window"]
                return rows
            return original(pid=pid, kind=kind)

        self.list_surfaces = scripted  # type: ignore[assignment]


@pytest.fixture()
def surface_manager():
    backend = FakeSurfaceBackend()
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    return mgr, backend


class TestSurfaceSnapshot:
    def test_snapshot_lists_owned_surfaces(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.snapshot()
        rows = out.get("surfaces") or []
        by_hwnd = {int(row["hwnd"]): row for row in rows}
        assert 200 in by_hwnd and by_hwnd[200]["kind"] == "menu"
        assert 300 in by_hwnd and by_hwnd[300]["kind"] == "dialog"
        assert 400 not in by_hwnd  # 别的进程的菜单不混入

    def test_snapshot_targets_surface_by_hwnd(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.snapshot(surface_hwnd=200)
        assert out["success"] is True
        assert out["surface"]["hwnd"] == 200
        assert out["surface"]["kind"] == "menu"
        assert out["window"]["kind"] == "menu"

    def test_surface_snapshot_does_not_list_itself(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.snapshot(surface_hwnd=200)
        rows = out.get("surfaces") or []
        assert all(int(row["hwnd"]) != 200 for row in rows)

    def test_unknown_surface_hwnd_refused(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.snapshot(surface_hwnd=777)
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "ref_not_found"


class TestSurfaceSession:
    def test_click_element_uses_surface_session(self, surface_manager):
        mgr, backend = surface_manager
        snap = mgr.snapshot(surface_hwnd=200)
        out = mgr.click_element(index=0, surface_hwnd=200, generation=snap["generation"])
        assert out["success"] is True
        assert ("invoke", "42.1.7") in backend.calls

    def test_click_without_surface_snapshot_refused(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.click_element(index=0, surface_hwnd=200)
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "stale_generation"


class TestWaitSurface:
    def test_wait_surface_matches_existing(self, surface_manager, monkeypatch):
        monkeypatch.setattr(desktop_uia, "SURFACE_WAIT_POLL_S", 0.0)
        mgr, _ = surface_manager
        out = mgr.wait_surface("menu", window_title="记事本", timeout_ms=50)
        assert out["success"] is True
        assert out["matched"] is True
        assert out["surface"]["hwnd"] == 200

    def test_wait_surface_times_out_honestly(self, surface_manager, monkeypatch):
        monkeypatch.setattr(desktop_uia, "SURFACE_WAIT_POLL_S", 0.0)
        mgr, backend = surface_manager
        backend.surface_windows = {}
        out = mgr.wait_surface("menu", window_title="记事本", timeout_ms=0)
        assert out["success"] is True
        assert out["matched"] is False
        assert out["wait_timed_out"] is True
        assert out["surfaces"] == []

    def test_wait_surface_rejects_unknown_kind(self, surface_manager):
        mgr, _ = surface_manager
        out = mgr.wait_surface("bogus", window_title="记事本", timeout_ms=50)
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "missing_params"

    def test_wait_surface_polls_until_appears(self, surface_manager, monkeypatch):
        monkeypatch.setattr(desktop_uia, "SURFACE_WAIT_POLL_S", 0.0)
        mgr, backend = surface_manager
        backend.wait_script([[], [backend.surface_windows[200]]])
        out = mgr.wait_surface("menu", window_title="记事本", timeout_ms=500)
        assert out["matched"] is True
        assert out["surface"]["hwnd"] == 200

    def test_wait_surface_any_excludes_plain_windows(self, surface_manager, monkeypatch):
        monkeypatch.setattr(desktop_uia, "SURFACE_WAIT_POLL_S", 0.0)
        mgr, backend = surface_manager
        backend.surface_windows = {
            500: {"title": "普通窗口", "pid": 4242, "hwnd": 500, "kind": "window"},
            200: backend.surface_windows[200],
        }
        out = mgr.wait_surface("any", window_title="记事本", timeout_ms=50)
        assert out["matched"] is True
        assert out["surface"]["kind"] == "menu"
