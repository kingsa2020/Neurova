# -*- coding: utf-8 -*-
"""覆盖率分模块棘轮：按模块目录记录基线，只升不降；总 fail_under 保留为地板。

覆盖范围：纯逻辑（模块归组 / 按模块聚合 / 棘轮判定）与 CLI 接线（读取合并后的
coverage 数据、写回 JSON）。合成 coverage 数据由 coverage.py 真实生成，不 mock。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from coverage import Coverage

from neurova.ci import ci_ratchet_core
from scripts.ci import coverage_ratchet

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class TestModuleKey:
    def testGroupsByTopLevelModuleDirectory(self):
        assert ci_ratchet_core.moduleKeyForSource(
            r"C:\repo\neurova\context\pool.py") == "neurova/context"
        assert ci_ratchet_core.moduleKeyForSource(
            "/home/runner/work/neurova/neurova/neurova/security/url_guard.py"
        ) == "neurova/security"
        assert ci_ratchet_core.moduleKeyForSource(
            "/repo/neurova/api/endpoints/tool_layers.py") == "neurova/api"
        assert ci_ratchet_core.moduleKeyForSource(
            "/repo/neurova/context_pool.py") == "neurova"
        assert ci_ratchet_core.moduleKeyForSource(
            "/work/neurova/tests/unit/context/test_sample.py") is None
        assert ci_ratchet_core.moduleKeyForSource("/tmp/sample.py") is None


class TestModuleMeasurement:
    def testMeasuresStatementsPerModuleDirectory(self, tmp_path):
        pkg = tmp_path / "neurova" / "context"
        pkg.mkdir(parents=True)
        source = pkg / "sample.py"
        source.write_text(
            "def covered():\n"
            "    return 1\n"
            "\n"
            "def uncovered():\n"
            "    return 2\n",
            encoding="utf-8",
        )
        dataFile = tmp_path / ".coverage.module"
        measured = Coverage(
            data_file=str(dataFile), config_file=False, include=["*/context/*.py"]
        )
        measured.start()
        namespace = {}
        exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), namespace)
        namespace["covered"]()
        measured.stop()
        measured.save()

        percentages = ci_ratchet_core.measureCoverageByModule(dataFile)
        assert percentages is not None
        assert percentages["neurova/context"] == pytest.approx(75.0, abs=0.01)

    def testNoDataReturnsNone(self, tmp_path):
        dataFile = tmp_path / ".coverage.empty"
        measured = Coverage(data_file=str(dataFile), config_file=False)
        measured.start()
        measured.stop()
        measured.save()
        assert ci_ratchet_core.measureCoverageByModule(dataFile) is None


class TestModuleRatchetJudge:
    def testImprovementBumpsBaseline(self):
        passed, updated, regressions = ci_ratchet_core.judgeModuleRatchet(
            {"neurova/context": 75.0, "neurova/security": 55.0},
            {"neurova/context": 60.0, "neurova/security": 55.0},
        )
        assert passed is True
        assert regressions == []
        assert updated == {"neurova/context": 75.0, "neurova/security": 55.0}

    def testRegressionIsRedAndKeepsRecordedBaseline(self):
        passed, updated, regressions = ci_ratchet_core.judgeModuleRatchet(
            {"neurova/context": 50.0},
            {"neurova/context": 60.0},
        )
        assert passed is False
        assert updated == {"neurova/context": 60.0}
        assert regressions and "neurova/context" in regressions[0]

    def testNewModuleIsSeededAtActualValue(self):
        passed, updated, regressions = ci_ratchet_core.judgeModuleRatchet(
            {"neurova/api": 42.5},
            {},
        )
        assert passed is True and regressions == []
        assert updated == {"neurova/api": 42.5}

    def testRecordedModuleMissingFromDataCountsAsZero(self):
        passed, updated, regressions = ci_ratchet_core.judgeModuleRatchet(
            {},
            {"neurova/context": 60.0},
        )
        assert passed is False
        assert updated == {"neurova/context": 60.0}
        assert regressions


class TestRatchetCliIntegration:
    @staticmethod
    def _seedProject(tmp_path: Path) -> Path:
        pkg = tmp_path / "neurova" / "context"
        pkg.mkdir(parents=True)
        source = pkg / "sample.py"
        source.write_text(
            "def covered():\n"
            "    return 1\n"
            "\n"
            "def uncovered():\n"
            "    return 2\n",
            encoding="utf-8",
        )
        dataFile = tmp_path / ".coverage.merged"
        measured = Coverage(
            data_file=str(dataFile), config_file=False, include=["*/context/*.py"]
        )
        measured.start()
        namespace = {}
        exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), namespace)
        namespace["covered"]()
        measured.stop()
        measured.save()
        return dataFile

    def testCliBumpsTotalAndModuleBaselines(self, tmp_path):
        dataFile = self._seedProject(tmp_path)
        ratchetFile = tmp_path / "ratchet.json"
        ratchetFile.write_text(
            json.dumps({"fail_under": 0, "modules": {"neurova/context": 50.0}}),
            encoding="utf-8",
        )

        code = coverage_ratchet.main(
            ["--merged", str(dataFile), "--ratchet", str(ratchetFile), "--floor", "0"]
        )

        assert code == 0
        saved = json.loads(ratchetFile.read_text(encoding="utf-8"))
        assert saved["fail_under"] == pytest.approx(75.0, abs=0.01)
        assert saved["modules"]["neurova/context"] == pytest.approx(75.0, abs=0.01)

    def testCliFailsWhenModuleDropsBelowBaseline(self, tmp_path):
        dataFile = self._seedProject(tmp_path)
        ratchetFile = tmp_path / "ratchet.json"
        original = json.dumps(
            {"fail_under": 0, "modules": {"neurova/context": 90.0}},
            ensure_ascii=False,
        )
        ratchetFile.write_text(original, encoding="utf-8")

        code = coverage_ratchet.main(
            ["--merged", str(dataFile), "--ratchet", str(ratchetFile), "--floor", "0"]
        )

        assert code == 1
        assert json.loads(ratchetFile.read_text(encoding="utf-8"))["modules"][
            "neurova/context"
        ] == 90.0

    def testCliFailsWhenRecordedModuleHasNoCoverageData(self, tmp_path):
        dataFile = tmp_path / ".coverage.sample"
        sample = tmp_path / "sample.py"
        sample.write_text("def value():\n    return 1\n\nvalue()\n", encoding="utf-8")
        measured = Coverage(data_file=str(dataFile), config_file=False)
        measured.start()
        exec(compile(sample.read_text(encoding="utf-8"), str(sample), "exec"), {})
        measured.stop()
        measured.save()
        ratchetFile = tmp_path / "ratchet.json"
        ratchetFile.write_text(
            json.dumps({"fail_under": 0, "modules": {"neurova/context": 50.0}}),
            encoding="utf-8",
        )

        code = coverage_ratchet.main(
            ["--merged", str(dataFile), "--ratchet", str(ratchetFile), "--floor", "0"]
        )

        assert code == 1


class TestRepoRatchetConfig:
    def testRatchetJsonCarriesModuleBaselinesAndTotalFloor(self):
        ratchetPayload = json.loads(
            (PROJECT_ROOT / "scripts" / "ci" / "coverage_ratchet.json").read_text(
                encoding="utf-8"
            )
        )
        assert ratchetPayload["fail_under"] >= 60, "总 fail_under 必须保留为地板"
        modules = ratchetPayload.get("modules")
        assert isinstance(modules, dict) and modules, "分模块棘轮必须记录各模块目录基线"
        for name, baseline in modules.items():
            assert name == "neurova" or name.startswith("neurova/"), (
                f"模块基线键必须是 neurova 包内模块目录：{name!r}"
            )
            assert 0.0 <= float(baseline) <= 100.0

    def testBothCiSidesKeepTheSameCoverageRatchetInvocation(self):
        command = (
            "scripts/ci/coverage_ratchet.py --merged data/coverage/.coverage.merged "
            "--ratchet scripts/ci/coverage_ratchet.json --floor 60"
        )
        workflow = yaml.safe_load(
            (PROJECT_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        )
        ghRuns = "\n".join(
            str(step.get("run", ""))
            for step in workflow["jobs"]["coverage"]["steps"]
        )
        assert command in ghRuns
        cnbText = (PROJECT_ROOT / ".cnb.yml").read_text(encoding="utf-8")
        assert command in cnbText, "cnb 侧覆盖率棘轮命令与 GitHub 侧同源"
