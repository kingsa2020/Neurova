# -*- coding: utf-8 -*-
"""卡 A：语义点击的效果见证（ActionRecord effect 诚实档）。

现状问题：五级递降链只要投递成功就报 confirmed + delivery_ack——`InvokePattern.Invoke`
只是投递回执，不证明应用真的做了什么。本卡在动作前后读「效果见证」：
目标消失 / 值变化 / 开关变化 / 焦点移入 / 窗口集变化（surface 打开或窗口关闭）。
读到 -> confirmed + 对应证据；读不到 -> unverifiable（已投递未验证）+ retry=reobserve。
"""

import pytest

from neurova.computer_use import desktop_uia
from tests.unit.computer_use.test_desktop_uia import FakeUIABackend, make_element


@pytest.fixture(autouse=True)
def _fastWitness(monkeypatch):
    """见证轮询退化为单次复读（不引入真实等待）。"""
    monkeypatch.setattr(desktop_uia, "EFFECT_WITNESS_TIMEOUT_S", 0.0)
    monkeypatch.setattr(desktop_uia, "EFFECT_WITNESS_POLL_S", 0.0)


def _state(**overrides):
    base = {
        "alive": True,
        "value": None,
        "toggled": None,
        "focused": False,
        "pid": 4242,
        "windows": (100,),
    }
    base.update(overrides)
    return base


def _manager(backend):
    mgr = desktop_uia.DesktopUIAManager(backend=backend)
    mgr.snapshot()
    return mgr


class TestEffectWitness:
    def test_targetGoneReportsConfirmedWithWindowChange(self):
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state(alive=False)]
        out = _manager(backend).click_element(index=0)

        assert out["success"] is True
        result = out["action_result"]
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["window_change"]

    def test_noObservedChangeIsHonestlyUnverifiable(self):
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state()]
        out = _manager(backend).click_element(index=0)

        assert out["success"] is True
        result = out["action_result"]
        assert result["effect"] == "unverifiable"
        assert result["evidence"] == ["delivery_ack"]
        assert result["delivery"] == "background"
        assert result["retry"] == "reobserve"

    def test_valueChangeUsesValueReadbackEvidence(self):
        backend = FakeUIABackend()
        backend.elements = [make_element(settable=True)]
        # 真实后端对可写元素读到的是空串而非 None（None 只表示读取失败）
        backend.effect_states = [_state(value=""), _state(value="已输入")]
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["value_readback"]

    def test_toggleChangeUsesValueReadbackEvidence(self):
        backend = FakeUIABackend()
        backend.elements = [make_element(invokable=False, togglable=True)]
        backend.effect_states = [_state(toggled=0), _state(toggled=1)]
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["route"] == "uia"
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["value_readback"]

    def test_focusMovedIsWindowChange(self):
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state(focused=True)]
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["window_change"]

    def test_surfaceOpenedIsWindowChange(self):
        backend = FakeUIABackend()
        backend.effect_states = [_state(), _state(windows=(100, 200))]
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["window_change"]

    def test_windowClosedIsWindowChange(self):
        backend = FakeUIABackend()
        backend.effect_states = [_state(windows=(100, 200)), _state(windows=(200,))]
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["effect"] == "confirmed"
        assert result["evidence"] == ["window_change"]

    def test_backendWithoutWitnessStaysUnverifiable(self):
        class NoWitnessBackend(FakeUIABackend):
            read_effect_state = None

        backend = NoWitnessBackend()
        out = _manager(backend).click_element(index=0)

        result = out["action_result"]
        assert result["effect"] == "unverifiable"
        assert result["evidence"] == ["delivery_ack"]
        assert result["retry"] == "reobserve"

    def test_refused_routeKeepsRefusedContract(self, monkeypatch):
        """见证只改成功档；全链拒绝仍是 refused + 精确拒绝码。"""
        monkeypatch.delenv("NEUROVA_ALLOW_GLOBAL_INPUT", raising=False)
        backend = FakeUIABackend()
        backend.elements = [make_element(
            invokable=False, togglable=False, expandable=False,
            legacy_default=False, rect=(5, 5, 10, 10),
        )]
        backend.post_click_ok = False
        out = _manager(backend).click_element(index=0)

        assert out["success"] is False
        assert out["action_result"]["effect"] == "refused"
        assert out["action_result"]["refusal_code"] == "background_unavailable"
