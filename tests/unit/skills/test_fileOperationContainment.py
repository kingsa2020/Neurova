# -*- coding: utf-8 -*-
"""C3 file_operation 绝对路径 containment。

根因（审计 NEW-AGENT-1）：
- `_resolve()` 对绝对路径只查 `protectedDataPathReason()` 后直接放行，
  可读写删工作区外任意宿主文件；相对路径才有 base_dir containment。

判据：
- 所有路径（含绝对路径、注入 `_base_dir` 后的路径）resolve 后必须落在
  允许的 base_dir 之内，越界 fail-closed 且不落盘/不删除；
- base_dir 内的绝对路径仍正常可用。
"""

from __future__ import annotations

import pytest

from neurova.skills.builtin.file_operation_executor import FileOperationSkillExecutor


def _layout(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    return workspace, outside


class TestAbsolutePathOutsideBaseIsRejected:
    def test_writeOutsideBaseRejectedAndNotWritten(self, tmp_path):
        workspace, outside = _layout(tmp_path)
        target = outside / "evil.txt"
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        result = exe.execute({
            "operation": "write",
            "file_path": str(target),
            "content": "pwned",
        })

        assert result.success is False, "绝对路径越出 base_dir 仍写入成功"
        assert not target.exists(), "越界绝对路径落盘了"
        assert "越界" in (result.error or "") or "不在允许" in (result.error or "")

    def test_readOutsideBaseRejected(self, tmp_path):
        workspace, outside = _layout(tmp_path)
        secret = outside / "secret.txt"
        secret.write_text("host-secret", encoding="utf-8")
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        result = exe.execute({"operation": "read", "file_path": str(secret)})

        assert result.success is False, "绝对路径越出 base_dir 仍读取成功"
        assert "host-secret" not in str(result.output or {})
        assert "host-secret" not in (result.error or "")

    def test_deleteOutsideBaseRejectedAndFilePreserved(self, tmp_path):
        workspace, outside = _layout(tmp_path)
        victim = outside / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        result = exe.execute({"operation": "delete", "file_path": str(victim)})

        assert result.success is False, "绝对路径越出 base_dir 仍删除成功"
        assert victim.exists(), "越界绝对路径被删除"
        assert victim.read_text(encoding="utf-8") == "keep"

    def test_listOutsideBaseRejected(self, tmp_path):
        workspace, outside = _layout(tmp_path)
        (outside / "leak.txt").write_text("x", encoding="utf-8")
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        result = exe.execute({"operation": "list", "file_path": str(outside)})

        assert result.success is False, "绝对路径越出 base_dir 仍列举成功"
        assert "leak.txt" not in str(result.output or {})

    def test_injectedBaseDirStillContainsAbsolutePath(self, tmp_path):
        """per-call `_base_dir` 覆盖后，绝对路径仍受该工作区 containment 约束。"""
        workspace, outside = _layout(tmp_path)
        target = outside / "escape.txt"
        exe = FileOperationSkillExecutor()

        result = exe.execute({
            "operation": "write",
            "file_path": str(target),
            "content": "x",
            "_base_dir": str(workspace),
        })

        assert result.success is False
        assert not target.exists()


class TestAbsolutePathInsideBaseStillWorks:
    def test_absolutePathsInsideBaseCanWriteReadDelete(self, tmp_path):
        workspace, _outside = _layout(tmp_path)
        target = workspace / "inside.txt"
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        write = exe.execute({
            "operation": "write",
            "file_path": str(target),
            "content": "hello",
        })
        assert write.success is True, write.error
        assert target.read_text(encoding="utf-8") == "hello"

        read = exe.execute({"operation": "read", "file_path": str(target)})
        assert read.success is True, read.error
        assert read.output["content"] == "hello"

        listed = exe.execute({"operation": "list", "file_path": str(workspace)})
        assert listed.success is True, listed.error
        assert any(e.get("name") == "inside.txt" for e in listed.output["entries"])

        deleted = exe.execute({"operation": "delete", "file_path": str(target)})
        assert deleted.success is True, deleted.error
        assert not target.exists()

    def test_relativeEscapeStillRejected(self, tmp_path):
        workspace, _outside = _layout(tmp_path)
        exe = FileOperationSkillExecutor(base_dir=str(workspace))

        result = exe.execute({
            "operation": "read",
            "file_path": "../outside/secret.txt",
        })
        assert result.success is False


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
