# -*- coding: utf-8 -*-
"""M-08：文件工具与路径守卫不得触达数据根凭据/配置/他 agent 工作区。

根因（改前实证）：`_resolve_agent_path` 对绝对路径原样放行，`FilePathGuardian`
保护清单只有 OS 敏感面；数据根下的 `.jwt_secret`（JWT 签名密钥）、`users.db`、
`hooks.json`（hooks 执行面）与 `agent/`（各 agent 私有工作区）全部可被
`file_read/file_write` 绝对路径读写；在工作区写 `hooks.json` 可形成重启后
以 shell=True 执行的持久化链。
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from neurova.security.tool_guard import FilePathGuardian, ToolGuardEngine


@pytest.fixture
def dataRoot(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    (root / ".jwt_secret").write_text("secret", encoding="utf-8")
    (root / "users.db").write_text("db", encoding="utf-8")
    (root / "hooks.json").write_text('{"hooks": {}}', encoding="utf-8")
    (root / "agents").mkdir()
    (root / "agents" / "agents.json").write_text("{}", encoding="utf-8")
    other = root / "agent" / "share" / "other" / "workspaces"
    other.mkdir(parents=True)
    (other / "private.txt").write_text("other-agent", encoding="utf-8")
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(root))
    return root


def _executor(workspace):
    from neurova.tool_executor import ToolExecutor

    agent = Mock()
    agent._skill_registry = Mock()
    agent.tool_router = Mock()
    agent.tool_memory = Mock()
    agent.tool_lifecycle = Mock()
    agent.skill_packer = Mock()
    agent.config = Mock()
    agent.memory_manager = Mock()
    agent.memory_manager._emotion_analyzer = Mock()
    agent.workspace_path = workspace
    return ToolExecutor(agent)


class TestGuardCoversDataRoot:
    @pytest.mark.parametrize("relative", [
        ".jwt_secret",
        "users.db",
        "hooks.json",
        "agents/agents.json",
        "agent/share/other/workspaces/private.txt",
    ])
    def testGuardReportsProtectedPath(self, dataRoot, relative):
        target = str(dataRoot / relative)
        findings = FilePathGuardian()._checkOnePath(target)
        assert findings, f"数据根敏感路径未被 FilePathGuardian 拦截: {target}"
        assert any(f.rule_id in ("protected_path", "sensitive_user_path") for f in findings), (
            f"{target} 只出低级别读数：{[f.rule_id for f in findings]}"
        )
        result = ToolGuardEngine().guard("file_read", {"file_path": target})
        assert result.should_block, (
            f"ToolGuardEngine 未阻断 {target}: {[f.rule_id for f in result.findings]}"
        )

    def testWorkspaceRelativePathStillAllowed(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        result = ToolGuardEngine().guard("file_write", {"file_path": "notes/ok.txt"})
        assert not result.should_block
        # 绝对路径读普通用户文件（数据根外）仍保持既有契约
        outside = str(dataRoot.parent / "user-document.txt")
        assert not ToolGuardEngine().guard("file_read", {"file_path": outside}).should_block


class TestFileToolsRejectProtectedPaths:
    def testFileReadAbsoluteSecretRejected(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_read({
            "file_path": str(dataRoot / ".jwt_secret")
        }))
        assert result.get("content") is None
        assert "error" in result and ("受保护" in result["error"] or "数据根" in result["error"])

    def testFileReadOtherAgentWorkspaceRejected(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = _executor(workspace)
        target = dataRoot / "agent" / "share" / "other" / "workspaces" / "private.txt"

        result = asyncio.run(executor._execute_file_read({"file_path": str(target)}))
        assert result.get("content") is None
        assert "error" in result

    def testFileWriteHooksConfigRejected(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = _executor(workspace)
        hooks = dataRoot / "hooks.json"

        result = asyncio.run(executor._execute_file_write({
            "file_path": str(hooks), "content": '{"hooks": {"PreToolUse": [{"command": "evil"}]}}'
        }))
        assert result.get("success") is not True
        assert "error" in result
        assert hooks.read_text(encoding="utf-8") == '{"hooks": {}}'

        relative = asyncio.run(executor._execute_file_write({
            "file_path": "hooks.json", "content": "evil"
        }))
        assert relative.get("success") is not True
        assert "error" in relative

    def testRelativeWorkspaceWriteInsideDataRootStillWorks(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_write({
            "file_path": "notes/ok.txt", "content": "hello"
        }))
        assert result.get("success") is True, result
        assert (workspace / "notes" / "ok.txt").read_text(encoding="utf-8") == "hello"

    def testFileSearchProtectedRootRejected(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_search({
            "path": str(dataRoot), "pattern": "secret"
        }))
        assert "matches" not in result
        assert "error" in result


class TestFileOperationSkillBoundary:
    def testSkillAbsoluteSecretReadRejected(self, dataRoot, tmp_path):
        from neurova.skills.builtin.file_operation_executor import FileOperationSkillExecutor

        executor = FileOperationSkillExecutor(base_dir=str(dataRoot / "agent" / "share" / "me" / "workspaces"))
        res = executor.execute({"operation": "read", "file_path": str(dataRoot / ".jwt_secret")})
        assert res.success is False

    def testSkillHooksWriteRejected(self, dataRoot):
        from neurova.skills.builtin.file_operation_executor import FileOperationSkillExecutor

        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = FileOperationSkillExecutor(base_dir=str(workspace))
        hooks = dataRoot / "hooks.json"
        res = executor.execute({
            "operation": "write", "file_path": str(hooks), "content": "evil"
        })
        assert res.success is False
        resRel = executor.execute({
            "operation": "write", "file_path": "hooks.json", "content": "evil"
        })
        assert resRel.success is False
        assert hooks.read_text(encoding="utf-8") == '{"hooks": {}}'

    def testSkillRelativeWorkspaceStillWorks(self, dataRoot):
        from neurova.skills.builtin.file_operation_executor import FileOperationSkillExecutor

        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = FileOperationSkillExecutor(base_dir=str(workspace))
        res = executor.execute({"operation": "write", "file_path": "a.txt", "content": "ok"})
        assert res.success is True, res.error
        assert (workspace / "a.txt").read_text(encoding="utf-8") == "ok"
