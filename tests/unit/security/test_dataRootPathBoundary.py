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

    def testOwnWorkspaceAbsolutePathAllowedWithWorkspaceContext(self, dataRoot):
        """agent 自身工作区虽在数据根下，凭工作区上下文必须放行。"""
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        target = workspace / "notes" / "ok.txt"

        result = ToolGuardEngine().guard(
            "file_read", {"file_path": str(target)}, workspace_path=str(workspace),
        )
        assert not result.should_block, [f.rule_id for f in result.findings]
        assert not [f for f in result.findings if f.rule_id == "protected_path"]

        # 无工作区上下文（旧调用方）仍保持原保护口径
        legacy = ToolGuardEngine().guard("file_read", {"file_path": str(target)})
        assert legacy.should_block

    def _protectedInCommand(self, result):
        return [f for f in result.findings if f.rule_id == "protected_path_in_command"]

    def testOwnWorkspaceCommandTextExemptWithWorkspaceContext(self, dataRoot):
        """computer_shell 命令文本里的自身工作区路径不得再触发受保护路径裁决。"""
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)

        result = ToolGuardEngine().guard(
            "computer_shell",
            {"command": f'where /r {workspace} "*.png"'},
            workspace_path=str(workspace),
        )
        assert not self._protectedInCommand(result), [
            f.message for f in self._protectedInCommand(result)
        ]
        # 无工作区上下文（旧调用方）仍保持原保护口径
        legacy = ToolGuardEngine().guard(
            "computer_shell", {"command": f'where /r {workspace} "*.png"'},
        )
        assert self._protectedInCommand(legacy)

        # 引号内带空格的自身工作区路径同样放行，其他 agent 工作区仍受保护
        spaced = workspace / "a b"
        spaced.mkdir(parents=True)
        quoted = ToolGuardEngine().guard(
            "computer_shell",
            {"command": f'start msedge "{spaced}\\index.html"'},
            workspace_path=str(workspace),
        )
        assert not self._protectedInCommand(quoted), [
            f.message for f in self._protectedInCommand(quoted)
        ]

        other = dataRoot / "agent" / "share" / "other" / "workspaces"
        blocked = ToolGuardEngine().guard(
            "computer_shell",
            {"command": f'dir /b "{other}\\private.txt"'},
            workspace_path=str(workspace),
        )
        assert self._protectedInCommand(blocked)


class TestRemoteDrivePathResolutionDoesNotBlock:
    def testGuardDoesNotResolveRemoteDrivePath(self, dataRoot, monkeypatch):
        """Windows 失联网络盘（DRIVE_REMOTE）路径不得进入 Path.resolve（SMB 超时会挂死守卫）。"""
        import os
        from pathlib import Path

        if os.name != "nt":
            pytest.skip("仅 Windows 盘符语义")
        from neurova.core import safe_paths

        monkeypatch.setattr(safe_paths, "_windowsDriveType", lambda drive: 4)
        originalResolve = Path.resolve

        def _guardedResolve(self, *args, **kwargs):
            if str(self).upper().startswith("Z:"):
                raise AssertionError(f"Path.resolve 不应作用于远程盘路径: {self}")
            return originalResolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", _guardedResolve)
        from neurova.security.protected_paths import (
            isWorkspaceExemptPath,
            protectedDataPathReason,
        )

        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        assert protectedDataPathReason("Z:/definitely/missing.txt") is None
        assert isWorkspaceExemptPath(
            "Z:/definitely/missing.txt", str(dataRoot), str(workspace)
        ) is False
        result = ToolGuardEngine().guard(
            "file_read",
            {"file_path": "Z:/definitely/missing.txt"},
            workspace_path=str(workspace),
        )
        assert isinstance(result.findings, list)

    def testUncPathsBypassResolve(self, monkeypatch):
        """UNC（反斜杠与正斜杠两种写法）必须先短路，不得进 Path.resolve（失联共享会阻塞）。"""
        import os
        from pathlib import Path

        if os.name != "nt":
            pytest.skip("仅 Windows UNC 语义")
        from neurova.core import safe_paths

        resolveCalled = []

        def _guardedResolve(self, *args, **kwargs):
            resolveCalled.append(str(self))
            return Path("C:/resolved-sentinel")

        monkeypatch.setattr(Path, "resolve", _guardedResolve)
        for raw in (r"\\unreachable-host\share\dir\file.txt",
                    "//unreachable-host/share/dir/file.txt"):
            assert safe_paths.isRemoteDrivePath(raw) is True
            resolved = safe_paths.resolvePathForBoundary(raw)
            assert resolved.replace("/", "\\").lower().startswith(
                "\\\\unreachable-host\\share\\"
            ), resolved
        assert resolveCalled == [], f"UNC 路径进入了 Path.resolve: {resolveCalled}"


class TestRunCodeCwdIsDeclaredPath:
    def testRunCodeCwdEntersGovernancePathSurface(self, dataRoot):
        """run_code.cwd 与 shell workdir 同为路径参数：声明 format=path 才进路径裁决面。"""
        from neurova.security.tool_guard import pathValuesForTool

        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        assert ("cwd", str(dataRoot)) in pathValuesForTool(
            "run_code", {"cwd": str(dataRoot)}
        )
        blocked = ToolGuardEngine().guard(
            "run_code",
            {"code": "print(1)", "cwd": str(dataRoot)},
            workspace_path=str(workspace),
        )
        assert [f for f in blocked.findings if f.rule_id == "protected_path"]
        allowed = ToolGuardEngine().guard(
            "run_code",
            {"code": "print(1)", "cwd": str(workspace)},
            workspace_path=str(workspace),
        )
        assert not [f for f in allowed.findings if f.rule_id == "protected_path"]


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

    def testFileListDefaultBaseOwnWorkspaceAllowed(self, dataRoot):
        """file_list 缺省基准=自身工作区（在数据根下）必须可枚举。"""
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        (workspace / "note.txt").write_text("own", encoding="utf-8")
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_list({"pattern": "*.txt"}))

        assert "error" not in result, result
        assert result["files"] == [str(workspace / "note.txt")]

    def testFileListExplicitOwnWorkspaceAllowed(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        (workspace / "note.txt").write_text("own", encoding="utf-8")
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_list({
            "pattern": "*.txt", "path": str(workspace),
        }))

        assert "error" not in result, result
        assert result["files"] == [str(workspace / "note.txt")]

    def testFileReadAbsoluteOwnWorkspaceAllowed(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        target = workspace / "note.txt"
        target.write_text("own", encoding="utf-8")
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_read({
            "file_path": str(target),
        }))

        assert result.get("content") == "own", result

    def testFileSearchOwnWorkspaceAllowed(self, dataRoot):
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        (workspace / "note.txt").write_text("needle", encoding="utf-8")
        executor = _executor(workspace)

        result = asyncio.run(executor._execute_file_search({
            "path": str(workspace), "pattern": "needle",
        }))

        assert "error" not in result, result
        assert result["matches"][0]["file"].endswith("note.txt")

    def testOwnWorkspaceExemptionStillRejectsSecrets(self, dataRoot):
        """工作区豁免不越过凭据/其他 agent 边界。"""
        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        linked_file = workspace / "link.txt"
        link_created = True
        try:
            linked_file.symlink_to(dataRoot / ".jwt_secret")
        except OSError:
            link_created = False  # Windows 无符号链接特权
        executor = _executor(workspace)

        secret = asyncio.run(executor._execute_file_read({
            "file_path": str(dataRoot / ".jwt_secret"),
        }))
        assert "error" in secret and secret.get("content") is None
        if link_created:
            linked = asyncio.run(executor._execute_file_read({
                "file_path": str(linked_file),
            }))
            assert "error" in linked and linked.get("content") is None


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

    def testSkillAbsoluteOwnWorkspaceAllowed(self, dataRoot):
        from neurova.skills.builtin.file_operation_executor import FileOperationSkillExecutor

        workspace = dataRoot / "agent" / "share" / "me" / "workspaces"
        workspace.mkdir(parents=True)
        executor = FileOperationSkillExecutor(base_dir=str(workspace))
        target = workspace / "abs.txt"
        res = executor.execute({
            "operation": "write", "file_path": str(target), "content": "ok",
        })
        assert res.success is True, res.error
        read = executor.execute({"operation": "read", "file_path": str(target)})
        assert read.success is True and read.output["content"] == "ok"
