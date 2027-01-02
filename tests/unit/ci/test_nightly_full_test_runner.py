# -*- coding: utf-8 -*-
"""夜间全量分片执行器（runner）的常驻判据。

执行器负责把矩阵分片真正交给 pytest，并把每片读数落成可读报告：
- **逐文件字面传参**：文件列表走子进程参数数组，不经 shell 切词；
- **耗时与峰值 RSS**：每片记录墙钟耗时与子进程峰值 RSS（平台不支持时为 None，
  不伪装成 0）；
- **失败不阻断**：测试失败写进报告并返回 0（夜间巡检不是合并门禁），
  显式 `--fail-on-test-failure` 才传播非零；
- **汇总可读**：聚合各片 JSON，输出 Markdown 表格与失败用例清单，写入 step summary。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from scripts.ci import nightly_full_test_runner as runner


class TestCommandConstruction:
    def testPytestCommandPassesFilesLiterally(self):
        files = ["tests/unit/api/test_a.py", "tests/unit/a b/test_c.py"]
        command = runner.buildPytestCommand(files)
        assert command[0] == sys.executable
        assert command[1:4] == ["-m", "pytest", "-q"]
        assert "--no-header" in command
        assert command[command.index("-p") + 1] == "no:cacheprovider"
        assert command[command.index("--timeout") + 1] == "1500"
        assert command[-2:] == files, "文件路径必须原样逐个交给 pytest，不经 shell 切词"

    def testRunnerSubcommandForAllShardsUsesFreshProcessPerShard(self):
        command = runner.buildShardRunnerCommand(
            shard=3, reportDir=Path("nightly-reports"), maxFilesPerShard=80
        )
        assert command[0] == sys.executable
        assert command[1].endswith("nightly_full_test_runner.py")
        assert command[command.index("--shard") + 1] == "3"
        assert command[command.index("--report-dir") + 1] == "nightly-reports"
        assert command[command.index("--max-files-per-shard") + 1] == "80"
        assert command[command.index("--shard-timeout") + 1] == str(
            runner.DEFAULT_SHARD_TIMEOUT_SECONDS
        )
        assert "--fail-on-test-failure" not in command
        strict = runner.buildShardRunnerCommand(
            shard=1,
            reportDir=Path("r"),
            shardTimeout=60,
            failOnTestFailure=True,
        )
        assert strict[strict.index("--shard-timeout") + 1] == "60"
        assert "--fail-on-test-failure" in strict


class TestOutcomeParsing:
    def testExtractsSummaryAndFailedTests(self):
        log = (
            "F.F\n"
            "=================================== FAILURES ===================================\n"
            "FAILED tests/unit/api/test_a.py::test_one - AssertionError: boom\n"
            "ERROR tests/unit/core/test_b.py::test_two - RuntimeError: setup\n"
            "=========================== short test summary info ============================\n"
            "1 failed, 1 passed, 1 error in 12.34s\n"
        )
        outcome = runner.parsePytestOutcome(log)
        assert outcome["summary"] == "1 failed, 1 passed, 1 error in 12.34s"
        assert outcome["failedTests"] == [
            "tests/unit/api/test_a.py::test_one",
            "tests/unit/core/test_b.py::test_two",
        ]

    def testEmptyLogIsHonest(self):
        outcome = runner.parsePytestOutcome("")
        assert outcome["summary"] == ""
        assert outcome["failedTests"] == []


class TestRunShard:
    @staticmethod
    def _clock(values):
        iterator = iter(values)
        return lambda: next(iterator)

    def testPassingShardWritesReportWithDurationAndRssFields(self, tmp_path):
        probe = tmp_path / "test_probe_ok.py"
        probe.write_text("def test_probe_ok():\n    assert 1 == 1\n", encoding="utf-8")
        reportDir = tmp_path / "reports"

        report = runner.runShard(
            files=[str(probe)],
            label="smoke",
            shard=0,
            reportDir=reportDir,
            cwd=tmp_path,
            clock=self._clock([10.0, 14.5]),
        )

        assert report["status"] == "passed"
        assert report["exitCode"] == 0
        assert report["durationSeconds"] == 4.5
        assert report["fileCount"] == 1
        assert "peakRssKib" in report and "peakRssMiB" in report
        assert report["peakRssKib"] is None or report["peakRssKib"] > 0
        assert "passed" in report["summary"]
        assert report["failedTests"] == []
        written = json.loads((reportDir / "shard-00.json").read_text(encoding="utf-8"))
        assert written == report
        assert (reportDir / "shard-00.log").is_file()

    def testFailingShardIsReportedButDoesNotRaise(self, tmp_path):
        probe = tmp_path / "test_probe_red.py"
        probe.write_text(
            "def test_probe_red():\n    assert False, 'nightly probe red'\n",
            encoding="utf-8",
        )
        reportDir = tmp_path / "reports"

        report = runner.runShard(
            files=[str(probe)],
            label="smoke",
            shard=7,
            reportDir=reportDir,
            cwd=tmp_path,
            clock=self._clock([1.0, 3.0]),
        )

        assert report["status"] == "failed"
        assert report["exitCode"] != 0
        assert report["durationSeconds"] == 2.0
        assert any("test_probe_red" in item for item in report["failedTests"])
        assert (reportDir / "shard-07.json").is_file()

    def testNonBlockingByDefaultButStrictFlagPropagates(self):
        failed = {"status": "failed", "exitCode": 1}
        passed = {"status": "passed", "exitCode": 0}
        assert runner.processExitCode(failed, failOnTestFailure=False) == 0
        assert runner.processExitCode(failed, failOnTestFailure=True) == 1
        assert runner.processExitCode(passed, failOnTestFailure=True) == 0

    def testShardTimeoutKillsHangingProcessAndReportsTimeout(self, tmp_path, monkeypatch):
        """收集/退出阶段挂住时，单用例 --timeout 管不到——必须有分片级硬超时。"""
        probe = tmp_path / "test_probe_hang.py"
        probe.write_text("def test_probe_hang():\n    pass\n", encoding="utf-8")
        reportDir = tmp_path / "reports"

        class HangingProc:
            returncode = None

            def __init__(self):
                self.killed = False

            def wait(self, timeout=None):
                if not self.killed and timeout is not None:
                    raise runner.subprocess.TimeoutExpired("pytest", timeout)
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9
                return None

        proc = HangingProc()
        monkeypatch.setattr(runner.subprocess, "Popen", lambda *a, **k: proc)

        report = runner.runShard(
            files=[str(probe)],
            label="hang",
            shard=5,
            reportDir=reportDir,
            cwd=tmp_path,
            clock=self._clock([1.0, 31.0]),
            shardTimeout=30,
        )

        assert proc.killed is True, "分片超时必须终止挂住的子进程"
        assert report["status"] == "timeout"
        assert report["timedOut"] is True
        assert report["exitCode"] == -9
        assert report["shardTimeoutSeconds"] == 30
        assert "超过分片时限" in report["summary"]
        assert (reportDir / "shard-05.json").is_file()
        assert runner.processExitCode(report, failOnTestFailure=False) == 0
        assert runner.processExitCode(report, failOnTestFailure=True) == 1


class TestAggregation:
    @staticmethod
    def _writeReport(directory: Path, name: str, payload: dict) -> None:
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _seedReports(self, directory: Path) -> None:
        self._writeReport(
            directory / "nightly-report-1",
            "shard-01.json",
            {
                "version": 1,
                "shard": 1,
                "label": "tests/unit/api",
                "fileCount": 120,
                "durationSeconds": 100.5,
                "peakRssKib": 512000,
                "peakRssMiB": 500.0,
                "exitCode": 0,
                "status": "passed",
                "summary": "300 passed in 100.50s",
                "failedTests": [],
                "logFile": "shard-01.log",
            },
        )
        self._writeReport(
            directory / "nightly-report-2",
            "shard-02.json",
            {
                "version": 1,
                "shard": 2,
                "label": "tests/unit/core",
                "fileCount": 80,
                "durationSeconds": 250.25,
                "peakRssKib": 1048576,
                "peakRssMiB": 1024.0,
                "exitCode": 1,
                "status": "failed",
                "summary": "2 failed, 90 passed in 250.25s",
                "failedTests": [
                    "tests/unit/core/test_x.py::test_bad",
                    "tests/unit/core/test_y.py::test_worse",
                ],
                "logFile": "shard-02.log",
            },
        )

    def testAggregateCombinesReportsAndRendersMarkdown(self, tmp_path):
        self._seedReports(tmp_path)
        combined = runner.aggregateReports(tmp_path)
        assert combined["shardCount"] == 2
        assert combined["fileCount"] == 200
        assert combined["passedShards"] == 1
        assert combined["failedShards"] == 1
        assert combined["totalDurationSeconds"] == 350.75
        assert combined["maxDurationSeconds"] == 250.25
        assert combined["maxPeakRssKib"] == 1048576
        assert len(combined["failedTests"]) == 2
        assert combined["failedTests"][0]["shard"] == 2

        markdown = runner.renderMarkdownSummary(combined)
        assert "## 夜间全量测试报告" in markdown
        assert "tests/unit/api" in markdown and "tests/unit/core" in markdown
        assert "test_bad" in markdown
        assert "2" in markdown and "200" in markdown

    def testAggregateCliWritesCombinedJsonAndSummary(self, tmp_path, capsys):
        self._seedReports(tmp_path)
        code = runner.main(["--aggregate", str(tmp_path), "--summary"])
        assert code == 0
        combined = json.loads((tmp_path / "combined.json").read_text(encoding="utf-8"))
        assert combined["shardCount"] == 2
        out = capsys.readouterr().out
        assert "## 夜间全量测试报告" in out

    def testAggregateWithoutReportsFailsLoudly(self, tmp_path, capsys):
        code = runner.main(["--aggregate", str(tmp_path)])
        assert code == 1
        assert "未找到" in capsys.readouterr().err

    def testMissingExpectedShardsAreMarkedIncompleteNotDropped(self, tmp_path):
        """某片没产出报告时，聚合不得缩小分母——缺片必须明确记为未完成。"""
        self._writeReport(
            tmp_path / "nightly-report-1",
            "shard-01.json",
            {
                "version": 1,
                "shard": 1,
                "label": "tests/unit/api",
                "fileCount": 80,
                "durationSeconds": 10.0,
                "peakRssKib": None,
                "peakRssMiB": None,
                "exitCode": 0,
                "status": "passed",
                "summary": "80 passed in 10.00s",
                "failedTests": [],
                "logFile": "shard-01.log",
            },
        )
        combined = runner.aggregateReports(tmp_path, expectedShards=3, expectedFiles=200)
        assert combined["shardCount"] == 3
        assert combined["reportedShards"] == 1
        assert combined["passedShards"] == 1
        assert combined["failedShards"] == 2
        assert combined["missingShards"] == [2, 3]
        assert combined["expectedFileCount"] == 200
        assert combined["missingFileCount"] == 120
        assert combined["fileCountMatches"] is False
        markdown = runner.renderMarkdownSummary(combined)
        assert "缺失" in markdown and "shard 2" in markdown
        assert "全部分片通过" not in markdown
        assert runner.aggregateExitCode(combined, failOnTestFailure=False) == 0
        assert runner.aggregateExitCode(combined, failOnTestFailure=True) == 1

    def testFailedShardWithoutNamedTestsStillNotReportedAsAllPassed(self):
        combined = {
            "version": 1,
            "shardCount": 1,
            "reportedShards": 1,
            "missingShards": [],
            "fileCount": 10,
            "expectedFileCount": None,
            "missingFileCount": 0,
            "fileCountMatches": True,
            "passedShards": 0,
            "failedShards": 1,
            "totalDurationSeconds": 5.0,
            "maxDurationSeconds": 5.0,
            "maxPeakRssKib": None,
            "shards": [
                {
                    "shard": 1,
                    "label": "tests/unit/core",
                    "fileCount": 10,
                    "durationSeconds": 5.0,
                    "peakRssMiB": None,
                    "exitCode": -9,
                    "status": "timeout",
                    "summary": "超过分片时限 30s，已终止进程",
                    "failedTests": [],
                    "logFile": "shard-01.log",
                }
            ],
            "failedTests": [],
        }
        markdown = runner.renderMarkdownSummary(combined)
        assert "全部分片通过" not in markdown
        assert "失败/未完成分片" in markdown
        assert "exitCode=-9" in markdown and "shard-01.log" in markdown

    def testStrictAggregateReturnsFailureOnFailedShard(self, tmp_path, capsys):
        self._writeReport(
            tmp_path / "shard-01.json",
            "shard-01.json",
            {
                "version": 1,
                "shard": 1,
                "label": "tests/unit/core",
                "fileCount": 1,
                "durationSeconds": 1.0,
                "peakRssKib": None,
                "peakRssMiB": None,
                "exitCode": 1,
                "status": "failed",
                "summary": "1 failed in 1.00s",
                "failedTests": ["tests/unit/core/test_x.py::test_bad"],
                "logFile": "shard-01.log",
            },
        )
        assert runner.main(["--aggregate", str(tmp_path)]) == 0
        assert runner.main(["--aggregate", str(tmp_path), "--fail-on-test-failure"]) == 1
        capsys.readouterr()
