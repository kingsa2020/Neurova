# -*- coding: utf-8 -*-
"""CLI 跨进程恢复：exportSession/importSession + runtime_id 实时重解析。

判据：
- 导出快照不含 `_control`（JSON 可序列化）；
- 新 manager 导入后，动作前按 runtime_id 在实时树唯一命中才投递；
- 找不到（ref_not_found）/多候选（ambiguous_ref）/窗口已关（stale_generation）如实拒绝；
- 动作后 generation 递增并可再次导出；surface 会话同链路。
"""

import pytest

from neurova.computer_use import desktop_uia
from tests.unit.computer_use.test_desktop_uia import FakeUIABackend, make_element


class ResumeBackend(FakeUIABackend):
    """补 get_window(window_title, surface_hwnd) 与可关窗开关。"""

    def __init__(self):
        super().__init__()
        self.surface_windows = {}
        self.resume_window_found = True

    def _base_window(self):
        return {"title": "记事本", "rect": (0, 0, 800, 600), "pid": 4242,
                "hwnd": 100, "kind": "window", "_control": object()}

    def get_window(self, window_title=None, surface_hwnd=None):
        if surface_hwnd is not None:
            if not self.resume_window_found:
                return None
            if int(surface_hwnd) == 100:
                return self._base_window()
            return self.surface_windows.get(int(surface_hwnd))
        return super().get_window(window_title)


def _new_manager(backend):
    return desktop_uia.DesktopUIAManager(backend=backend)


class TestExportImport:
    def test_export_strips_control_handles(self):
        backend = ResumeBackend()
        mgr = _new_manager(backend)
        mgr.snapshot(window_title="记事本")
        payload = mgr.exportSession(window_title="记事本")
        assert payload is not None
        assert payload["session_key"] == "win:记事本"
        assert payload["generation"] == 1
        assert payload["elements"]
        assert all("_control" not in el for el in payload["elements"])

    def test_export_unknown_key_is_none(self):
        mgr = _new_manager(ResumeBackend())
        assert mgr.exportSession(window_title="不存在") is None

    def test_import_rejects_bad_payload(self):
        mgr = _new_manager(ResumeBackend())
        assert mgr.importSession(None) is False
        assert mgr.importSession({"schema": 99, "session_key": "win:x"}) is False
        assert mgr.importSession({
            "schema": 1, "session_key": "win:x", "generation": 1,
            "window": {}, "elements": [],
        }) is False


class TestResumeClick:
    def test_click_resolves_runtime_id_across_managers(self):
        backend = ResumeBackend()
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        second = _new_manager(backend)
        assert second.importSession(payload) is True
        backend.calls.clear()
        out = second.click_element(
            index=0, window_title="记事本", generation=payload["generation"],
        )

        assert out["success"] is True
        assert ("walk", desktop_uia.RESUME_MAX_NODES, desktop_uia.RESUME_MAX_DEPTH) in backend.calls
        assert ("invoke", "42.1.7") in backend.calls
        after = second.exportSession(window_title="记事本")
        assert after["generation"] == payload["generation"] + 1

    def test_set_value_resolves_runtime_id_across_managers(self):
        backend = ResumeBackend()
        backend.elements = [make_element(settable=True)]
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        second = _new_manager(backend)
        second.importSession(payload)
        backend.calls.clear()
        out = second.set_value(
            value="hello", index=0, window_title="记事本",
            generation=payload["generation"],
        )

        assert out["success"] is True
        assert ("set_value", "42.1.7", "hello") in backend.calls

    def test_missing_element_refuses_ref_not_found(self):
        backend = ResumeBackend()
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        backend.elements = [make_element(runtime_id="99.9", name="别的", rect=(0, 0, 1, 1))]
        second = _new_manager(backend)
        second.importSession(payload)
        out = second.click_element(index=0, window_title="记事本",
                                   generation=payload["generation"])

        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "ref_not_found"

    def test_identity_fallback_unique_match_works(self):
        """快照元素无 runtime_id 时按 role+name+rect 唯一兜底。"""
        backend = ResumeBackend()
        backend.elements = [make_element(runtime_id=None)]
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        second = _new_manager(backend)
        second.importSession(payload)
        out = second.click_element(index=0, window_title="记事本",
                                   generation=payload["generation"])
        assert out["success"] is True

    def test_identity_fallback_ambiguous_refuses(self):
        backend = ResumeBackend()
        backend.elements = [make_element(runtime_id=None)]
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        backend.elements = [make_element(runtime_id="1.1"), make_element(runtime_id="2.2")]
        second = _new_manager(backend)
        second.importSession(payload)
        out = second.click_element(index=0, window_title="记事本",
                                   generation=payload["generation"])
        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "ambiguous_ref"

    def test_duplicate_runtime_id_refuses_ambiguous(self):
        backend = ResumeBackend()
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        backend.elements = [make_element(), make_element()]
        second = _new_manager(backend)
        second.importSession(payload)
        out = second.click_element(index=0, window_title="记事本",
                                   generation=payload["generation"])

        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "ambiguous_ref"

    def test_closed_window_refuses_stale(self):
        backend = ResumeBackend()
        first = _new_manager(backend)
        first.snapshot(window_title="记事本")
        payload = first.exportSession(window_title="记事本")

        second = _new_manager(backend)
        second.importSession(payload)
        backend.resume_window_found = False
        out = second.click_element(index=0, window_title="记事本",
                                   generation=payload["generation"])

        assert out["success"] is False
        assert out["action_result"]["refusal_code"] == "stale_generation"


class TestResumeSurface:
    def test_surface_session_resumes_by_hwnd(self):
        backend = ResumeBackend()
        backend.surface_windows[200] = {
            "title": "文件", "rect": (0, 0, 200, 300), "pid": 4242,
            "hwnd": 200, "kind": "menu", "_control": object(),
        }
        first = _new_manager(backend)
        first.snapshot(surface_hwnd=200)
        payload = first.exportSession(surface_hwnd=200)
        assert payload["session_key"] == "surface:200"

        second = _new_manager(backend)
        second.importSession(payload)
        backend.calls.clear()
        out = second.click_element(
            index=0, surface_hwnd=200, generation=payload["generation"],
        )

        assert out["success"] is True
        assert ("invoke", "42.1.7") in backend.calls
