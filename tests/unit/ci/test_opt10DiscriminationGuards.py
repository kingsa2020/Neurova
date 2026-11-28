# -*- coding: utf-8 -*-
"""OPT-10 判别性反证：恒真断言、global 重定向、分片矩阵与收录门跳过口径。"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from neurova.core.ast_scan import parseSource
from scripts.ci import protected_shard_matrix
from scripts.ci_static_gate import _scopeChainAt

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_CI_DIR = PROJECT_ROOT / "scripts" / "ci"
if str(_CI_DIR) not in sys.path:
    sys.path.insert(0, str(_CI_DIR))
admission = importlib.import_module("protected_tests_admission_check")


def _check(files: list[str], cwd: Path) -> tuple:
    return admission.checkFiles(files, python=sys.executable, timeout=60, cwd=cwd)


class TestGlobalScopeRedirection:
    def testGlobalDeclarationSkipsEnclosingFunctionBinding(self):
        """`global STATES` 不能借外层函数的局部 import 冒充模块绑定。"""
        source = (
            "def outer():\n"
            "    from somewhere import STATES\n"
            "    def inner():\n"
            "        global STATES\n"
            "        return STATES\n"
        )
        tree = parseSource(source, filename="global_scope_probe.py")
        assert tree is not None
        assert "STATES" not in _scopeChainAt(tree, 5), (
            "global 声明仍继承了外层函数绑定，词法作用域复核会替错误名字作保"
        )

    def testNestedLocalBindingStillWinsOverOuterGlobal(self):
        """嵌套函数自己的局部 import 优先；修 global 不能把合法局部绑定一起删掉。"""
        source = (
            "def outer():\n"
            "    global STATES\n"
            "    def inner():\n"
            "        from somewhere import STATES\n"
            "        return STATES\n"
        )
        tree = parseSource(source, filename="global_scope_probe.py")
        assert tree is not None
        assert "STATES" in _scopeChainAt(tree, 5)


class TestShardMatrixRejectsInvalidDirectory:
    def testMissingShardNumberIsRejected(self, tmp_path):
        (tmp_path / "protected_tests.1.txt").write_text("", encoding="utf-8")
        (tmp_path / "protected_tests.3.txt").write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="连续"):
            protected_shard_matrix.shardNumbers(tmp_path)

    def testEmptyShardDirectoryIsRejected(self, tmp_path):
        with pytest.raises(ValueError, match="分片"):
            protected_shard_matrix.shardNumbers(tmp_path)

    def testEquivalentNumericNamesAreRejected(self, tmp_path):
        (tmp_path / "protected_tests.1.txt").write_text("", encoding="utf-8")
        (tmp_path / "protected_tests.01.txt").write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="重复"):
            protected_shard_matrix.shardNumbers(tmp_path)


class TestAdmissionUsesRealCandidateAndHonestSkipReading:
    def testRelativeCandidateIsResolvedFromRepositoryRoot(self, tmp_path, monkeypatch):
        """当前进程仓里恰有同名真文件时，也不能拿它替代候选仓里的红灯文件。"""
        monkeypatch.chdir(PROJECT_ROOT)
        relative = "tests/unit/test_knowledge_repository.py"
        candidate = tmp_path / relative
        candidate.parent.mkdir(parents=True)
        candidate.write_text(
            "def test_candidate_is_red():\n    assert False, 'wrong candidate tree'\n",
            encoding="utf-8",
        )
        ok, report = _check([relative], tmp_path)
        assert not ok, "收录门运行了候选仓之外的同名文件，把红灯候选放行"
        assert "candidate_is_red" in "\n".join(report), report

    def testAllSkippedCandidateIsNotReportedAsGreen(self, tmp_path):
        probe = tmp_path / "test_all_skipped_probe.py"
        probe.write_text(
            "import pytest\n"
            "@pytest.mark.skip(reason='probe skipped')\n"
            "def test_not_executed():\n    assert True\n",
            encoding="utf-8",
        )
        ok, report = _check([str(probe)], tmp_path)
        assert not ok, "零通过、只有跳过的候选被收录门称为全绿"
        joined = "\n".join(report)
        assert "跳过" in joined or "skipped" in joined, joined

    def testMixedSkippedRunDoesNotClaimEverythingPassed(self, tmp_path):
        probe = tmp_path / "test_mixed_skip_probe.py"
        probe.write_text(
            "import pytest\n"
            "def test_executed():\n    assert True\n"
            "@pytest.mark.skip(reason='probe skipped')\n"
            "def test_not_executed():\n    assert False\n",
            encoding="utf-8",
        )
        ok, report = _check([str(probe)], tmp_path)
        assert ok, "有真实通过用例的候选不应被误拒"
        joined = "\n".join(report)
        assert "跳过" in joined or "skipped" in joined, joined
        assert "单跑全绿" not in joined, joined
