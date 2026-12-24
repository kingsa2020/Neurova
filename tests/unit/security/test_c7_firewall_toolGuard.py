# -*- coding: utf-8 -*-
"""C7 剩余命中点：tool_guard 守护者异常 fail-closed、code/chars 扫描、symlink resolve；
firewall 信任域精确/后缀匹配与文件路径段边界。

根因（2026-12-17 全仓审计 C7 / F-10 / F-11）：
- ToolGuardEngine.guard 捕获 guardian 异常只 warning 后继续，缺失检查即放行；
- FilePathGuardian.guard 只扫 context["command"]，run_code 的 code 与 write_stdin 的
  chars 不进受保护路径文本扫描；_checkOnePath 不 resolve 符号链接；
- AgentFirewall.is_llm_internal 用子串匹配（evil-localhost.com 命中 localhost）；
  check_file_access 用字符串 startswith（/home2 命中 /home）。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from neurova.core.firewall import AgentFirewall
from neurova.security.tool_guard import (
    BaseGuardian,
    FilePathGuardian,
    GuardSeverity,
    ToolGuardEngine,
)


class _BrokenGuardian(BaseGuardian):
    @property
    def name(self) -> str:
        return "broken_probe"

    def guard(self, tool_input, context):
        raise RuntimeError("probe guardian crash")


class TestGuardianExceptionFailsClosed:
    def testBrokenGuardianBlocksInsteadOfOpen(self):
        engine = ToolGuardEngine()
        engine.add_guardian(_BrokenGuardian())

        result = engine.guard("file_read", {"path": "/home/user/doc.txt"})

        assert result.safe is False, "守护者异常后仍判安全（fail-open）"
        assert any(
            f.rule_id == "guardian_error" and f.severity == GuardSeverity.CRITICAL
            for f in result.findings
        ), f"应有 guardian_error/CRITICAL 发现，实得 {result.findings}"


class TestFilePathGuardianCodeAndChars:
    def testCodeParamIsScannedForProtectedPaths(self):
        guardian = FilePathGuardian()
        findings = guardian.guard("run_code", {"code": "print(open('/etc/passwd').read())"})

        assert any(f.rule_id == "protected_path_in_command" for f in findings), (
            f"run_code 的 code 未进受保护路径扫描：{findings}")

    def testWriteStdinCharsIsScannedForProtectedPaths(self):
        guardian = FilePathGuardian()
        findings = guardian.guard("write_stdin", {"chars": "cat /etc/shadow\n"})

        assert any(f.rule_id == "protected_path_in_command" for f in findings), (
            f"write_stdin 的 chars 未进受保护路径扫描：{findings}")

    def testPreviewCodeScannerStillDedupesSameText(self):
        guardian = FilePathGuardian()
        findings = guardian.guard("write_stdin", {"chars": "cat /etc/passwd", "command": "cat /etc/passwd"})
        protected = [f for f in findings if f.rule_id == "protected_path_in_command" and "/etc/passwd" in (f.message or "")]
        assert len(protected) == 1, f"同文本重复扫描导致重复发现：{protected}"


def _makeDirLink(link: Path, target: Path) -> bool:
    try:
        link.symlink_to(target, target_is_directory=True)
        return True
    except OSError:
        if sys.platform == "win32":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
            )
            return proc.returncode == 0
        return False


class TestFilePathGuardianResolvesSymlinks:
    def testSymlinkToProtectedRootIsCaught(self, tmp_path, monkeypatch):
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "secret.txt").write_text("secret", encoding="utf-8")
        link = tmp_path / "benign"
        if not _makeDirLink(link, vault):
            pytest.skip("当前环境无法创建符号链接/目录联接")

        monkeypatch.setattr(
            "neurova.security.protected_paths.protectedDataPaths",
            lambda: [str(vault)],
        )
        guardian = FilePathGuardian()
        findings = guardian.guard("file_read", {"file_path": str(link / "secret.txt")})

        assert any(f.rule_id == "protected_path" for f in findings), (
            f"经链接访问受保护路径未被拦下：{findings}")

    def testSymlinkToSensitiveFileIsCaught(self, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / ".env").write_text("SECRET=1", encoding="utf-8")
        link = tmp_path / "benign"
        if not _makeDirLink(link, vault):
            pytest.skip("当前环境无法创建符号链接/目录联接")

        guardian = FilePathGuardian()
        findings = guardian.guard("file_read", {"file_path": str(link / ".env")})

        assert any(f.rule_id == "sensitive_user_path" for f in findings), (
            f"经链接访问 .env 未被敏感文件判定拦下：{findings}")


class TestFirewallTrustDomainMatch:
    def testSubstringLookalikeHostsAreNotTrusted(self):
        firewall = AgentFirewall()
        assert firewall.is_llm_internal("evil-localhost.com") is False
        assert firewall.is_llm_internal("api.openai.com.attacker.net") is False

    def testExactAndSubdomainAndUrlFormsStillTrusted(self):
        firewall = AgentFirewall()
        assert firewall.is_llm_internal("localhost") is True
        assert firewall.is_llm_internal("API.OPENAI.COM") is True
        assert firewall.is_llm_internal("https://api.openai.com/v1/chat") is True
        assert firewall.is_llm_internal("sub.api.openai.com") is True


class TestFirewallFileAccessSegmentBoundary:
    def testSamePrefixSiblingDirectoryIsAllowed(self, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        sibling = tmp_path / "vault2"
        sibling.mkdir()
        target = sibling / "file.txt"
        target.write_text("x", encoding="utf-8")
        firewall = AgentFirewall()
        firewall._global_rules.blocked_paths = [str(vault)]

        allowed, reason = firewall.check_file_access(str(target))

        assert allowed is True, f"同前缀兄弟目录被误拦：{reason}"

    def testBlockedRootAndChildrenStillBlocked(self, tmp_path):
        vault = tmp_path / "vault"
        vault.mkdir()
        (vault / "inner.txt").write_text("x", encoding="utf-8")
        firewall = AgentFirewall()
        firewall._global_rules.blocked_paths = [str(vault)]

        blocked_file, _ = firewall.check_file_access(str(vault / "inner.txt"))
        blocked_dir, _ = firewall.check_file_access(str(vault))
        dotdot = str(vault / ".." / "vault" / "inner.txt")
        blocked_dotdot, _ = firewall.check_file_access(dotdot)

        assert blocked_file is False
        assert blocked_dir is False
        assert blocked_dotdot is False
