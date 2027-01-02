# -*- coding: utf-8 -*-
"""夜间全量测试分片矩阵与两侧接线的常驻判据。

夜间全量层负责「受保护子集之外」的测试文件：PR 快层只跑 914 条受保护条目，
其余测试文件此前没有任何自动执行面。本档钉四件事：

1. **矩阵完整且互斥**：从 `tests/` 枚举全部 `test_*.py`，排除受保护子集后，
   各分片并集恰好等于「全量 − 受保护」——漏一条、多一条、重一条都红；
2. **按目录族分片**：`tests/unit/<模块>` 等目录族为分组单位；大族按上限均衡切分，
   小族顺序装箱但不打散族内文件；
3. **GitHub 侧夜间 workflow**：`schedule + workflow_dispatch`、非 PR 阻断，
   矩阵由脚本输出派生、分片报告上传、汇总写入 step summary；
4. **cnb 侧同源接线**：`.cnb.yml` 的夜间全量流水线必须 `allowFailure: true`
   （非门禁不上报提交状态），且两侧调用同一份矩阵/执行脚本，不出现第二份口径。
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scripts.ci import nightly_full_test_matrix as matrix

PROJECT_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = PROJECT_ROOT / ".github" / "workflows" / "nightly-full-tests.yml"
CNB = PROJECT_ROOT / ".cnb.yml"


def _writeTree(root: Path, entries: dict) -> Path:
    for relative, content in entries.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


def _syntheticRepo(tmp_path: Path, testFiles: list, protected: list) -> Path:
    entries = {rel: "def test_probe():\n    assert True\n" for rel in testFiles}
    entries["scripts/ci/protected_tests.txt"] = "\n".join(protected) + "\n"
    entries["tests/unit/api/helper.py"] = "VALUE = 1\n"
    return _writeTree(tmp_path, entries)


class TestDiscoveryAndExclusion:
    def testDiscoversOnlyTestFilesUnderTestsRoot(self, tmp_path):
        root = _syntheticRepo(
            tmp_path,
            [
                "tests/unit/api/test_b.py",
                "tests/unit/test_a.py",
                "tests/integration/test_c.py",
            ],
            [],
        )
        found = matrix.discoverTestFiles(root)
        assert found == [
            "tests/integration/test_c.py",
            "tests/unit/api/test_b.py",
            "tests/unit/test_a.py",
        ], "只枚举 tests/ 下 test_*.py，且顺序稳定"
        assert "tests/unit/api/helper.py" not in found

    def testProtectedEntriesAreExcludedVerbatim(self, tmp_path):
        root = _syntheticRepo(
            tmp_path,
            [
                "tests/unit/api/test_a.py",
                "tests/unit/api/test_b.py",
                "tests/unit/core/test_c.py",
            ],
            [
                "# 整行注释",
                "tests/unit/api/test_a.py  # 行内注释也要认",
                "tests/unit/core/test_c.py",
            ],
        )
        protected = matrix.readProtectedEntries(root)
        assert protected == {
            "tests/unit/api/test_a.py",
            "tests/unit/core/test_c.py",
        }
        assert matrix.unprotectedTestFiles(root) == ["tests/unit/api/test_b.py"]

    def testRealRepoExclusionMatchesSingleSourceReader(self):
        allFiles = set(matrix.discoverTestFiles(PROJECT_ROOT))
        protected = matrix.readProtectedEntries(PROJECT_ROOT)
        unprotected = matrix.unprotectedTestFiles(PROJECT_ROOT)
        assert len(protected) > 500, f"受保护子集现读 {len(protected)} 条，量级不对"
        assert len(allFiles) > 1000, f"tests/ 下 test_*.py 现读 {len(allFiles)} 条"
        assert set(unprotected) == allFiles - protected, (
            "排除结果与「全量 − 受保护」不等：漏跑/多跑都会让夜间覆盖失真"
        )
        assert not (set(unprotected) & protected)
        assert len(unprotected) > 500, "受保护子集之外应当还有大量待夜间覆盖的测试文件"


class TestFamilyGroupingAndShards:
    def testFamilyFollowsModuleDirectory(self, tmp_path):
        root = _syntheticRepo(
            tmp_path,
            [
                "tests/unit/api/test_a.py",
                "tests/unit/api/nested/test_b.py",
                "tests/unit/test_top.py",
                "tests/integration/test_c.py",
                "tests/api/test_d.py",
                "tests/test_root.py",
            ],
            [],
        )
        grouped = matrix.groupByFamily(matrix.discoverTestFiles(root))
        assert set(grouped) == {
            "tests/unit/api",
            "tests/unit",
            "tests/integration",
            "tests/api",
            "tests",
        }
        assert grouped["tests/unit/api"] == [
            "tests/unit/api/nested/test_b.py",
            "tests/unit/api/test_a.py",
        ]
        assert grouped["tests/unit"] == ["tests/unit/test_top.py"]

    def testShardsCoverEveryUnprotectedFileExactlyOnce(self):
        unprotected = matrix.unprotectedTestFiles(PROJECT_ROOT)
        shards = matrix.buildShards(unprotected, maxFilesPerShard=120)
        assert [s["shard"] for s in shards] == list(range(1, len(shards) + 1))
        seen = []
        for shard in shards:
            assert shard["files"], f"分片 {shard['shard']} 为空"
            assert len(shard["files"]) <= 120
            assert shard["count"] == len(shard["files"])
            assert shard["families"], "每个分片必须带目录族标签"
            seen.extend(shard["files"])
        assert len(seen) == len(set(seen)), "同一文件进了两个分片＝重复跑"
        assert set(seen) == set(unprotected), "分片并集不等于受保护子集之外的全量"
        assert len(shards) >= 2, "夜间全量必须真正分片，不得退回单进程一场跑完"

    def testLargeFamilyIsSplitBalancedWithStableLabels(self):
        files = [f"tests/unit/api/test_{i:02d}.py" for i in range(5)]
        shards = matrix.buildShards(files, maxFilesPerShard=2)
        assert [s["label"] for s in shards] == [
            "tests/unit/api#1",
            "tests/unit/api#2",
            "tests/unit/api#3",
        ]
        assert [len(s["files"]) for s in shards] == [2, 2, 1]
        assert shards[0]["families"] == ["tests/unit/api"]
        flattened = [f for s in shards for f in s["files"]]
        assert flattened == files, "切分不得改变族内文件顺序"

    def testSmallFamiliesArePackedWithoutBreakingFamilyContiguity(self):
        files = [
            "tests/unit/alpha/test_a1.py",
            "tests/unit/alpha/test_a2.py",
            "tests/unit/beta/test_b1.py",
            "tests/unit/beta/test_b2.py",
            "tests/unit/gamma/test_g1.py",
        ]
        shards = matrix.buildShards(files, maxFilesPerShard=3)
        assert len(shards) == 2, "小族应装箱合并，避免每族一个 job 的碎片矩阵"
        for shard in shards:
            assert len(shard["files"]) <= 3
        byFamily = {}
        for shard in shards:
            for entry in shard["files"]:
                family = matrix.familyOf(entry)
                byFamily.setdefault(family, set()).add(shard["shard"])
        assert all(len(shardsForFamily) == 1 for shardsForFamily in byFamily.values()), (
            "小族（不超过单片上限）不应被拆到多个分片"
        )
        seen = [f for s in shards for f in s["files"]]
        assert sorted(seen) == sorted(files)

    def testShardFilesForNumberReturnsOnlyThatShard(self):
        files = [f"tests/unit/api/test_{i:02d}.py" for i in range(5)]
        shards = matrix.buildShards(files, maxFilesPerShard=2)
        assert matrix.shardFilesFor(shards, 2) == shards[1]["files"]
        with pytest.raises(ValueError):
            matrix.shardFilesFor(shards, 99)


class TestOutputFormats:
    def testGithubOutputIsSingleLinePerKeyAndValidMatrix(self):
        files = [
            "tests/unit/api/test_a.py",
            "tests/unit/core/test_b.py",
        ]
        shards = matrix.buildShards(files, maxFilesPerShard=10)
        payload = matrix.matrixPayload(shards)
        lines = matrix.formatGithubOutput(shards)
        assert len(lines) == 3
        parsed = dict(line.split("=", 1) for line in lines)
        assert parsed["shardCount"] == "1"
        assert parsed["totalFiles"] == "2"
        assert "\n" not in parsed["matrix"]
        decoded = yaml.safe_load(parsed["matrix"])
        assert decoded == payload
        assert decoded["include"][0]["shard"] == 1
        assert decoded["include"][0]["count"] == 2
        assert decoded["include"][0]["label"] == "mixed-01"
        assert decoded["include"][0]["families"] == ["tests/unit/api", "tests/unit/core"]

    def testSummaryReportsCountsAndShards(self, tmp_path):
        root = _syntheticRepo(
            tmp_path,
            [
                "tests/unit/api/test_a.py",
                "tests/unit/api/test_b.py",
                "tests/unit/core/test_c.py",
                "tests/integration/test_d.py",
            ],
            ["tests/unit/core/test_c.py"],
        )
        lines = matrix.summaryLines(root, maxFilesPerShard=2)
        joined = "\n".join(lines)
        assert "4" in joined and "1" in joined and "3" in joined
        assert "tests/unit/api" in joined
        assert "tests/integration" in joined


class TestNightlyWorkflowWiring:
    @staticmethod
    def _loadWorkflow() -> dict:
        assert WORKFLOW.is_file(), f"缺少夜间全量 workflow：{WORKFLOW}"
        return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))

    @staticmethod
    def _triggers(doc: dict) -> dict:
        for key in ("on", True):
            if key in doc:
                return doc[key]
        return {}

    def testTriggerIsScheduleAndManualOnly(self):
        triggers = self._triggers(self._loadWorkflow())
        assert isinstance(triggers, dict)
        assert "schedule" in triggers, "夜间全量必须带 schedule 触发"
        cron = triggers["schedule"][0]["cron"]
        assert len(cron.split()) == 5, f"cron 应为 5 段 POSIX：{cron!r}"
        assert "workflow_dispatch" in triggers, "夜间全量必须支持手动触发"
        assert "pull_request" not in triggers and "push" not in triggers, (
            "夜间全量是非 PR 阻断层：不得挂到 pull_request/push 上阻塞合并"
        )

    def testMatrixJobDerivesShardsFromScript(self):
        jobs = self._loadWorkflow()["jobs"]
        assert {"matrix", "full-tests", "report"} <= set(jobs)
        matrixJob = jobs["matrix"]
        assert matrixJob.get("outputs", {}).get("matrix") == (
            "${{ steps.matrix.outputs.matrix }}"
        )
        runs = "\n".join(
            str(step.get("run", "")) for step in matrixJob.get("steps", [])
        )
        assert "nightly_full_test_matrix.py --github-output" in runs
        assert "GITHUB_OUTPUT" in runs

    def testFullTestJobRunsEachShardThroughRunner(self):
        jobs = self._loadWorkflow()["jobs"]
        job = jobs["full-tests"]
        assert "matrix" in (job.get("needs") or [])
        assert (job.get("strategy") or {}).get("matrix") == (
            "${{ fromJSON(needs.matrix.outputs.matrix) }}"
        )
        runs = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
        flat = " ".join(runs.replace("\\\n", " ").split())
        assert "nightly_full_test_runner.py --shard ${{ matrix.shard }}" in flat
        assert "requirements-ci.lock" in runs, "夜间全量必须复用锁定的 CI 依赖"
        upload = [
            step for step in job.get("steps", [])
            if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        ]
        assert upload, "每片报告必须上传 artifact，否则汇总 job 无数据可读"
        assert upload[0].get("if") == "always()", "失败分片也要上传报告"

    def testReportJobAggregatesIntoStepSummary(self):
        jobs = self._loadWorkflow()["jobs"]
        job = jobs["report"]
        assert job.get("if") == "always()"
        runs = "\n".join(str(step.get("run", "")) for step in job.get("steps", []))
        flat = " ".join(runs.replace("\\\n", " ").split())
        assert "nightly_full_test_runner.py --aggregate nightly-reports --summary" in flat
        assert '--expected-shards "${{ needs.matrix.outputs.shardCount }}"' in flat
        assert '--expected-files "${{ needs.matrix.outputs.totalFiles }}"' in flat
        assert "GITHUB_STEP_SUMMARY" in runs
        assert any(
            str(step.get("uses", "")).startswith("actions/download-artifact@")
            for step in job.get("steps", [])
        )


class TestCnbCounterpartWiring:
    def testCnbHasNonGatingNightlyFullPipelineWithSameScripts(self):
        doc = yaml.safe_load(CNB.read_text(encoding="utf-8"))
        main = doc.get("main") or {}
        found = []
        for key, body in main.items():
            if not (isinstance(key, str) and key.startswith("crontab:")):
                continue
            for job in body if isinstance(body, list) else []:
                if isinstance(job, dict) and job.get("name") == "nightly-full-tests":
                    found.append((key, job))
        assert len(found) == 1, f"cnb 侧应恰好有一条 nightly-full-tests：{len(found)} 条"
        cronKey, job = found[0]
        assert len(cronKey.split(":", 1)[1].split()) == 5
        assert job.get("allowFailure") is True, (
            "夜间全量是非门禁流水线：不声明 allowFailure 会把失败写成提交状态失败"
        )
        scripts = "\n".join(
            str(stage.get("script", "")) for stage in job.get("stages", [])
        )
        assert "nightly_full_test_runner.py --all-shards" in scripts
        assert "requirements-ci.lock" in scripts, "cnb 侧同样装锁定依赖"
        assert any("timeout" in str(stage) for stage in job.get("stages", [])), (
            "夜间全量是长跑任务：每个 stage 必须声明 timeout"
        )
        workflowText = WORKFLOW.read_text(encoding="utf-8")
        for scriptName in ("nightly_full_test_matrix.py", "nightly_full_test_runner.py"):
            assert scriptName in workflowText and scriptName in scripts, (
                f"{scriptName} 必须在两侧同源接线，不能只有一侧跑"
            )
