# -*- coding: utf-8 -*-
"""P2：CUA 操作录制 → neurflow 草稿。

验收：
- 只录成功、会改桌面/页面状态的 computer_/browser_ 动作；只读观察/失败/远程
  会话管理不进录制；
- 敏感参数键打码、长文本截断；缓冲有上限，stop 清空、cancel 丢弃；
- stop 经既有 workflow definition storage 落 neurflow 草稿（start→agent→end），
  任务书含步骤与"每步重新观察"约束，元数据标记来源；
- 工具注册面/策略只读面/不可重现名单对账。
"""

import asyncio

import pytest

from neurova.computer_use import desktop_recorder


@pytest.fixture(autouse=True)
def _clean():
    desktop_recorder.resetForTest()
    yield
    desktop_recorder.resetForTest()


def _ok(**extra):
    return {"success": True, **extra}


class TestCapture:
    def test_records_successful_mutations_only(self):
        desktop_recorder.start("alice", "s1")
        desktop_recorder.capture("computer_click", {"x": 10, "y": 20}, _ok(),
                                 user_id="alice", session_id="s1")
        desktop_recorder.capture("computer_click", {"x": 1}, {"success": False},
                                 user_id="alice", session_id="s1")
        desktop_recorder.capture("computer_screenshot", {}, _ok(),
                                 user_id="alice", session_id="s1")
        desktop_recorder.capture("computer_remote_open", {}, _ok(),
                                 user_id="alice", session_id="s1")
        desktop_recorder.capture("browser_click", {"ref": "e1"}, _ok(),
                                 user_id="alice", session_id="s1")
        desktop_recorder.capture("browser_screenshot", {}, _ok(),
                                 user_id="alice", session_id="s1")
        actions = desktop_recorder.stop("alice", "s1")
        assert [a["tool"] for a in actions] == ["computer_click", "browser_click"]
        assert desktop_recorder.status("alice", "s1")["active"] is False

    def test_no_recording_is_noop(self):
        desktop_recorder.capture("computer_click", {"x": 1}, _ok(),
                                 user_id="alice", session_id="s1")
        assert desktop_recorder.stop("alice", "s1") == []

    def test_sessions_are_isolated(self):
        desktop_recorder.start("alice", "s1")
        desktop_recorder.capture("computer_click", {"x": 1}, _ok(),
                                 user_id="alice", session_id="s2")
        assert desktop_recorder.status("alice", "s1")["actions"] == 0

    def test_limit_enforced(self):
        desktop_recorder.start("alice", "s1", limit=2)
        for index in range(5):
            desktop_recorder.capture("computer_click", {"x": index}, _ok(),
                                     user_id="alice", session_id="s1")
        assert desktop_recorder.status("alice", "s1")["actions"] == 2

    def test_cancel_discards(self):
        desktop_recorder.start("alice", "s1")
        assert desktop_recorder.cancel("alice", "s1") is True
        assert desktop_recorder.status("alice", "s1")["active"] is False
        assert desktop_recorder.cancel("alice", "s1") is False

    def test_sensitive_params_redacted_and_text_truncated(self):
        desktop_recorder.start("alice", "s1")
        desktop_recorder.capture(
            "computer_type",
            {"text": "x" * 800, "password": "hunter2",
             "nested": {"api_key": "sk-1", "note": "ok"}},
            _ok(), user_id="alice", session_id="s1")
        params = desktop_recorder.stop("alice", "s1")[0]["params"]
        assert params["password"] == "***"
        assert params["nested"]["api_key"] == "***"
        assert params["nested"]["note"] == "ok"
        assert params["text"].endswith("…")
        assert len(params["text"]) == desktop_recorder.MAX_TEXT + 1


class TestTaskText:
    def test_replay_task_mentions_steps_and_reobserve(self):
        text = desktop_recorder.buildTaskText([
            {"tool": "computer_click", "params": {"x": 1, "y": 2}},
            {"tool": "computer_type", "params": {"text": "hello"}},
        ])
        assert "computer_click" in text and "computer_type" in text
        assert "重新观察" in text
        assert "1. computer_click" in text and "2. computer_type" in text


class _FakeStorage:
    def __init__(self, ok=True):
        self.saved = []
        self.ok = ok

    def save_workflow(self, workflow, user_id=None):
        self.saved.append((workflow, user_id))
        return self.ok


def _makeHarness(user="alice", agent="agent-1", session="s1"):
    from neurova.tool_layers.computer_record_tools import ComputerRecordToolsMixin

    class _Agent:
        current_session_id = session

    class Harness(ComputerRecordToolsMixin):
        _agent = _Agent()

        def _agent_identity(self):
            return user, agent

        async def _emit_computer_event(self, *args, **kwargs):
            return None

    return Harness()


class TestRecordTool:
    def test_stop_creates_neurflow_draft(self, monkeypatch):
        fake = _FakeStorage()
        monkeypatch.setattr(
            "neurova.collaboration.neurflow.workflow_definition_editor.getWorkflowDefinitionStorage",
            lambda: fake)
        harness = _makeHarness()

        started = asyncio.run(harness._execute_computer_record_workflow({"action": "start"}))
        assert started["active"] is True

        desktop_recorder.capture("computer_click", {"x": 5, "y": 6}, _ok(),
                                 user_id="alice", session_id="s1")
        result = asyncio.run(harness._execute_computer_record_workflow(
            {"action": "stop", "name": "登录流程"}))
        assert result["success"] is True, result
        assert result["action_count"] == 1
        assert result["workflow_id"]
        assert len(fake.saved) == 1

        workflow, owner = fake.saved[0]
        assert owner == "alice"
        assert workflow.name == "登录流程"
        assert [n.type for n in workflow.nodes] == [
            "builtin:start", "builtin:agent", "builtin:end"]
        assert workflow.status.value == "draft"
        assert workflow.agent_id == "agent-1"
        assert workflow.metadata["source"] == "desktop_recording"
        assert "computer_click" in workflow.nodes[1].config["task"]
        assert "重新观察" in workflow.nodes[1].config["task"]

    def test_stop_without_actions_reports_code(self):
        harness = _makeHarness()
        result = asyncio.run(harness._execute_computer_record_workflow({"action": "stop"}))
        assert result["success"] is False
        assert result["code"] == "no_actions"

    def test_status_and_cancel(self):
        harness = _makeHarness()
        asyncio.run(harness._execute_computer_record_workflow({"action": "start"}))
        desktop_recorder.capture("computer_click", {"x": 1}, _ok(),
                                 user_id="alice", session_id="s1")
        status = asyncio.run(harness._execute_computer_record_workflow({"action": "status"}))
        assert status["active"] is True and status["actions"] == 1
        cancelled = asyncio.run(
            harness._execute_computer_record_workflow({"action": "cancel"}))
        assert cancelled["cancelled"] is True

    def test_invalid_action(self):
        result = asyncio.run(_makeHarness()._execute_computer_record_workflow(
            {"action": "publish"}))
        assert result["success"] is False
        assert result["code"] == "invalid_params"

    def test_storage_failure_is_honest(self, monkeypatch):
        fake = _FakeStorage(ok=False)
        monkeypatch.setattr(
            "neurova.collaboration.neurflow.workflow_definition_editor.getWorkflowDefinitionStorage",
            lambda: fake)
        harness = _makeHarness()
        asyncio.run(harness._execute_computer_record_workflow({"action": "start"}))
        desktop_recorder.capture("computer_click", {"x": 1}, _ok(),
                                 user_id="alice", session_id="s1")
        result = asyncio.run(harness._execute_computer_record_workflow({"action": "stop"}))
        assert result["success"] is False
        assert result["code"] == "workflow_save_failed"


class TestRegistration:
    def test_tool_registered(self):
        from neurova.builtin_tools import get_registered_tool_names
        from neurova.tool_executor import COMPUTER_USE_TOOLS

        assert "computer_record_workflow" in get_registered_tool_names()
        assert "computer_record_workflow" in COMPUTER_USE_TOOLS

    def test_read_only_projection(self):
        from neurova.computer_use import runtime_policy as rp

        assert "computer_record_workflow" in rp.desktopReadOnlyTools()
