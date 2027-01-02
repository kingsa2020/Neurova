#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""夜间全量测试分片执行器：跑一片、量耗时与峰值 RSS、落报告；失败不阻断。

与 `scripts/ci/nightly_full_test_matrix.py` 同源：分片编号由矩阵脚本按目录族派生，
执行器按同一算法复算该片文件清单并逐条交给 pytest（参数数组，不经 shell 切词）。

报告语义：
- 每片落 `shard-<NN>.json` 与 `shard-<NN>.log`；
- 记录耗时、子进程峰值 RSS（平台不支持时为 `null`，不伪装成 0）、退出码与失败用例；
- 分片级硬超时覆盖收集/退出阶段挂死（单用例 `--timeout` 管不到），超时终止进程并记 `timeout`；
- 默认返回 0（夜间巡检不是合并门禁），`--fail-on-test-failure` 才传播测试失败；
- `--aggregate` 按预期分片数/文件数核对缺片，聚合输出 Markdown 表格供
  `$GITHUB_STEP_SUMMARY` 使用；缺片明确记为未完成，不缩小统计分母。

用法：
    python scripts/ci/nightly_full_test_runner.py --shard 1 --report-dir nightly-reports
    python scripts/ci/nightly_full_test_runner.py --all-shards --report-dir nightly-reports --summary
    python scripts/ci/nightly_full_test_runner.py --aggregate nightly-reports --summary \
        --expected-shards 29 --expected-files 2992
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from neurova.core.text_encoding import utf8ChildEnv  # noqa: E402
from scripts.ci import nightly_full_test_matrix as matrix  # noqa: E402

PYTEST_TIMEOUT_SECONDS = 1500
DEFAULT_SHARD_TIMEOUT_SECONDS = 30 * 60
_SUMMARY_PATTERN = re.compile(
    r"\b\d+\s+(passed|failed|errors?|skipped|xfailed|xpassed|deselected)\b"
)


def buildPytestCommand(files: List[str], python: Optional[str] = None) -> List[str]:
    """pytest 参数数组：文件路径逐条作为位置参数，不经 shell 切词。"""
    return [
        python or sys.executable,
        "-m",
        "pytest",
        "-q",
        "--no-header",
        "-p",
        "no:cacheprovider",
        "--timeout",
        str(PYTEST_TIMEOUT_SECONDS),
        *files,
    ]


def buildShardRunnerCommand(
    shard: int,
    reportDir: Path,
    maxFilesPerShard: int = matrix.DEFAULT_MAX_FILES_PER_SHARD,
    shardTimeout: float = DEFAULT_SHARD_TIMEOUT_SECONDS,
    failOnTestFailure: bool = False,
) -> List[str]:
    """`--all-shards` 为每片起独立执行器进程，保证峰值 RSS 与硬超时按片隔离。"""
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--shard",
        str(shard),
        "--report-dir",
        str(reportDir),
        "--max-files-per-shard",
        str(maxFilesPerShard),
        "--shard-timeout",
        str(shardTimeout),
    ]
    if failOnTestFailure:
        command.append("--fail-on-test-failure")
    return command


def parsePytestOutcome(logText: str) -> Dict[str, object]:
    """从 pytest 输出提取最后一行汇总与失败/错误用例名。"""
    summary = ""
    for line in reversed(logText.splitlines()):
        stripped = line.strip()
        if _SUMMARY_PATTERN.search(stripped):
            summary = stripped
            break
    failedTests: List[str] = []
    for line in logText.splitlines():
        stripped = line.strip()
        for prefix in ("FAILED ", "ERROR "):
            if not stripped.startswith(prefix):
                continue
            item = stripped[len(prefix):].split(" - ", 1)[0].strip()
            if item and item not in failedTests:
                failedTests.append(item)
    return {"summary": summary, "failedTests": failedTests}


def peakRssKib() -> Optional[int]:
    """当前进程已回收子进程的峰值 RSS（Linux KiB；平台不支持时返回 None）。"""
    try:
        import resource
    except ImportError:
        return None
    usage = int(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
    if sys.platform == "darwin":
        return usage // 1024
    return usage


def processExitCode(report: Dict[str, object], failOnTestFailure: bool) -> int:
    """默认非阻断（返回 0）；显式严格模式才传播测试失败。"""
    if report.get("status") == "passed":
        return 0
    return 1 if failOnTestFailure else 0


def runShard(
    files: List[str],
    label: str,
    shard: int,
    reportDir: Path,
    cwd: Optional[Path] = None,
    clock=None,
    python: Optional[str] = None,
    shardTimeout: float = DEFAULT_SHARD_TIMEOUT_SECONDS,
) -> Dict[str, object]:
    """执行一片测试并落 JSON/日志报告；测试失败或超时不抛异常。"""
    if shardTimeout <= 0:
        raise ValueError("shardTimeout 必须 > 0")
    reportDirectory = Path(reportDir)
    reportDirectory.mkdir(parents=True, exist_ok=True)
    clock = clock or time.monotonic
    command = buildPytestCommand(files, python=python)
    logName = f"shard-{shard:02d}.log"
    logPath = reportDirectory / logName
    started = clock()
    timedOut = False
    with logPath.open("w", encoding="utf-8", errors="replace") as logHandle:
        proc = subprocess.Popen(
            command,
            cwd=str(cwd or PROJECT_ROOT),
            stdout=logHandle,
            stderr=subprocess.STDOUT,
            env=utf8ChildEnv(),
        )
        try:
            proc.wait(timeout=shardTimeout)
        except subprocess.TimeoutExpired:
            timedOut = True
            proc.kill()
            proc.wait()
    elapsed = clock() - started
    exitCode = int(proc.returncode if proc.returncode is not None else -1)
    logText = logPath.read_text(encoding="utf-8", errors="replace")
    outcome = parsePytestOutcome(logText)
    rssKib = peakRssKib()
    if timedOut:
        status = "timeout"
        summary = f"超过分片时限 {shardTimeout:.0f}s，已终止进程"
    else:
        status = "passed" if exitCode == 0 else "failed"
        summary = outcome["summary"]
    report: Dict[str, object] = {
        "version": 1,
        "shard": shard,
        "label": label,
        "fileCount": len(files),
        "durationSeconds": round(float(elapsed), 2),
        "peakRssKib": rssKib,
        "peakRssMiB": round(rssKib / 1024.0, 1) if rssKib is not None else None,
        "exitCode": exitCode,
        "status": status,
        "timedOut": timedOut,
        "shardTimeoutSeconds": shardTimeout,
        "summary": summary,
        "failedTests": outcome["failedTests"],
        "logFile": logName,
    }
    (reportDirectory / f"shard-{shard:02d}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[shard {shard:02d}] {label}: {report['status']} "
        f"files={report['fileCount']} duration={report['durationSeconds']}s "
        f"peakRss={report['peakRssMiB'] if report['peakRssMiB'] is not None else 'n/a'}"
        f"{'MiB' if report['peakRssMiB'] is not None else ''} "
        f"exit={exitCode}"
    )
    return report


def aggregateReports(
    directory: Path,
    expectedShards: Optional[int] = None,
    expectedFiles: Optional[int] = None,
) -> Optional[Dict[str, object]]:
    """聚合目录（含嵌套 artifact 子目录）下全部 `shard-*.json`；无报告返回 None。

    `expectedShards` / `expectedFiles` 给出时按预期分片数核对：缺片列入
    `missingShards` 并计入失败分片（不缩小分母），文件数不足列入 `missingFileCount`。
    """
    base = Path(directory)
    if not base.is_dir():
        return None
    paths = sorted(
        path for path in base.rglob("shard-*.json")
        if path.is_file() and path.name != "combined.json"
    )
    if not paths:
        return None
    reports: List[Dict[str, object]] = []
    seenShards: set = set()
    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"分片报告损坏：{path}：{exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError(f"分片报告格式错误：{path}")
        shardNumber = payload.get("shard")
        if isinstance(shardNumber, int):
            if shardNumber in seenShards:
                raise ValueError(f"分片报告重复：shard {shardNumber}（{path}）")
            seenShards.add(shardNumber)
        reports.append(payload)
    reports.sort(key=lambda item: int(item.get("shard", 0)))
    failedTests: List[Dict[str, object]] = []
    for report in reports:
        for test in report.get("failedTests") or []:
            failedTests.append({
                "test": str(test),
                "shard": report.get("shard"),
                "label": report.get("label", ""),
            })
    rssValues = [
        int(report["peakRssKib"])
        for report in reports
        if isinstance(report.get("peakRssKib"), (int, float))
    ]
    durations = [float(report.get("durationSeconds", 0.0)) for report in reports]
    passedShards = sum(1 for report in reports if report.get("status") == "passed")
    observedFiles = sum(int(report.get("fileCount", 0)) for report in reports)
    if expectedShards is not None and expectedShards > 0:
        expectedSet = set(range(1, expectedShards + 1))
        missingShards = sorted(expectedSet - seenShards)
        totalShards = expectedShards
    else:
        missingShards = []
        totalShards = len(reports)
    if expectedFiles is not None and expectedFiles > 0:
        missingFileCount = max(0, expectedFiles - observedFiles)
        fileCountMatches = observedFiles == expectedFiles
    else:
        missingFileCount = 0
        fileCountMatches = True
    return {
        "version": 1,
        "shardCount": totalShards,
        "reportedShards": len(reports),
        "missingShards": missingShards,
        "fileCount": observedFiles,
        "expectedFileCount": expectedFiles if expectedFiles and expectedFiles > 0 else None,
        "missingFileCount": missingFileCount,
        "fileCountMatches": fileCountMatches,
        "passedShards": passedShards,
        "failedShards": totalShards - passedShards,
        "totalDurationSeconds": round(sum(durations), 2),
        "maxDurationSeconds": round(max(durations) if durations else 0.0, 2),
        "maxPeakRssKib": max(rssValues) if rssValues else None,
        "shards": reports,
        "failedTests": failedTests,
    }


def aggregateExitCode(combined: Dict[str, object], failOnTestFailure: bool) -> int:
    """聚合结果的退出码：默认 0；严格模式在有失败/超时/缺片时返回 1。"""
    if not failOnTestFailure:
        return 0
    if int(combined.get("failedShards", 0)) > 0 or combined.get("missingShards"):
        return 1
    return 0


def renderMarkdownSummary(combined: Dict[str, object]) -> str:
    """把聚合结果渲染成可读 Markdown（step summary / 终端摘要共用）。"""
    maxRss = combined.get("maxPeakRssKib")
    maxRssText = (
        f"{float(maxRss) / 1024.0:.1f} MiB" if isinstance(maxRss, (int, float)) else "n/a"
    )
    lines = [
        "## 夜间全量测试报告",
        "",
        f"- 分片数：{combined.get('shardCount', 0)}"
        f"（通过 {combined.get('passedShards', 0)} / 失败 {combined.get('failedShards', 0)}）",
        f"- 覆盖测试文件：{combined.get('fileCount', 0)} 个（受保护子集之外）",
        f"- 总耗时（各片之和）：{float(combined.get('totalDurationSeconds', 0.0)):.2f}s；"
        f"最慢分片：{float(combined.get('maxDurationSeconds', 0.0)):.2f}s",
        f"- 峰值 RSS 最大：{maxRssText}",
    ]
    if combined.get("missingShards"):
        lines.append(
            f"- 缺失报告分片：{combined.get('missingShards')}（计入未完成，不缩小分母）"
        )
    if combined.get("expectedFileCount") and not combined.get("fileCountMatches", True):
        lines.append(
            f"- 文件数核对：实际 {combined.get('fileCount', 0)} / 预期 "
            f"{combined.get('expectedFileCount')}（缺 {combined.get('missingFileCount', 0)}）"
        )
    lines.extend([
        "",
        "| 分片 | 目录族 | 文件数 | 耗时(s) | 峰值 RSS(MiB) | 结果 | 摘要 |",
        "|---:|---|---:|---:|---:|---|---|",
    ])
    for report in combined.get("shards") or []:
        rss = report.get("peakRssMiB")
        rssText = f"{float(rss):.1f}" if isinstance(rss, (int, float)) else "n/a"
        label = str(report.get("label", "")).replace("|", "\\|")
        summary = str(report.get("summary", "")).replace("|", "\\|")
        lines.append(
            f"| {report.get('shard')} | {label} | {report.get('fileCount', 0)} | "
            f"{float(report.get('durationSeconds', 0.0)):.2f} | {rssText} | "
            f"{report.get('status', '')} | {summary} |"
        )
    for number in combined.get("missingShards") or []:
        lines.append(f"| {number} | （缺失） | - | - | - | missing | 未产出报告 |")
    failedReports = [
        report for report in combined.get("shards") or []
        if report.get("status") != "passed"
    ]
    failedTests = combined.get("failedTests") or []
    if failedTests:
        lines.extend(["", "### 失败用例", ""])
        for item in failedTests:
            lines.append(
                f"- shard {item.get('shard')}（{item.get('label')}）：`{item.get('test')}`"
            )
    if failedReports:
        lines.extend(["", "### 失败/未完成分片", ""])
        for report in failedReports:
            lines.append(
                f"- shard {report.get('shard')}（{report.get('label')}）："
                f"status={report.get('status')} exitCode={report.get('exitCode')} "
                f"日志={report.get('logFile')}"
            )
    if combined.get("missingShards"):
        lines.extend(["", "### 缺失报告分片", ""])
        for number in combined.get("missingShards") or []:
            lines.append(f"- shard {number}：未产出报告（任务失败/超时/未启动）")
    allPassed = (
        int(combined.get("shardCount", 0)) > 0
        and int(combined.get("passedShards", 0)) == int(combined.get("shardCount", 0))
        and int(combined.get("failedShards", 0)) == 0
        and not combined.get("missingShards")
    )
    if allPassed:
        lines.extend(["", "全部分片通过。"])
    elif int(combined.get("failedShards", 0)) > 0 or combined.get("missingShards"):
        lines.extend(["", "存在未通过/未完成分片，详见上表与失败清单。"])
    return "\n".join(lines)


def _aggregateAndWrite(
    directory: Path,
    printSummary: bool,
    failOnTestFailure: bool = False,
    expectedShards: Optional[int] = None,
    expectedFiles: Optional[int] = None,
) -> int:
    combined = aggregateReports(
        directory,
        expectedShards=expectedShards,
        expectedFiles=expectedFiles,
    )
    if combined is None:
        print(f"未找到任何分片报告（{directory}）——先确认分片任务是否产出 shard-*.json", file=sys.stderr)
        return 1
    (Path(directory) / "combined.json").write_text(
        json.dumps(combined, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    markdown = renderMarkdownSummary(combined)
    if printSummary:
        print(markdown)
    else:
        print(json.dumps(combined, ensure_ascii=False, indent=2))
    return aggregateExitCode(combined, failOnTestFailure)


def _runAllShards(
    reportDir: Path,
    maxFilesPerShard: int,
    printSummary: bool,
    shardTimeout: float = DEFAULT_SHARD_TIMEOUT_SECONDS,
    failOnTestFailure: bool = False,
) -> int:
    shards = matrix.buildShards(matrix.unprotectedTestFiles(PROJECT_ROOT), maxFilesPerShard)
    expectedFiles = sum(int(shard["count"]) for shard in shards)
    reportDirectory = Path(reportDir)
    reportDirectory.mkdir(parents=True, exist_ok=True)
    for shard in shards:
        command = buildShardRunnerCommand(
            int(shard["shard"]),
            reportDirectory,
            maxFilesPerShard,
            shardTimeout=shardTimeout,
            failOnTestFailure=failOnTestFailure,
        )
        subprocess.run(command, cwd=str(PROJECT_ROOT), check=False)
    return _aggregateAndWrite(
        reportDirectory,
        printSummary,
        failOnTestFailure=failOnTestFailure,
        expectedShards=len(shards),
        expectedFiles=expectedFiles,
    )


def main(argv: List[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="夜间全量测试分片执行器")
    parser.add_argument("--shard", type=int, default=None, help="按矩阵分片号执行")
    parser.add_argument("--files", nargs="+", default=None, help="显式指定测试文件（冒烟/排查）")
    parser.add_argument("--label", default="", help="报告里的分片标签")
    parser.add_argument("--report-dir", type=Path, default=Path("nightly-reports"))
    parser.add_argument(
        "--max-files-per-shard",
        type=int,
        default=matrix.DEFAULT_MAX_FILES_PER_SHARD,
    )
    parser.add_argument(
        "--shard-timeout",
        type=float,
        default=DEFAULT_SHARD_TIMEOUT_SECONDS,
        help="单分片子进程硬超时（秒），覆盖收集/退出阶段挂死",
    )
    parser.add_argument("--all-shards", action="store_true", help="顺序跑全部分片并聚合")
    parser.add_argument("--aggregate", type=Path, default=None, help="聚合指定目录的分片报告")
    parser.add_argument("--expected-shards", type=int, default=0, help="预期分片数（缺片核对）")
    parser.add_argument("--expected-files", type=int, default=0, help="预期测试文件总数（缺片核对）")
    parser.add_argument("--summary", action="store_true", help="输出 Markdown 摘要")
    parser.add_argument("--fail-on-test-failure", action="store_true", help="测试失败时返回非零")
    args = parser.parse_args(argv)
    if args.shard_timeout <= 0:
        parser.error("--shard-timeout 必须 > 0")

    if args.aggregate is not None:
        return _aggregateAndWrite(
            args.aggregate,
            args.summary,
            failOnTestFailure=args.fail_on_test_failure,
            expectedShards=args.expected_shards or None,
            expectedFiles=args.expected_files or None,
        )
    if args.all_shards:
        return _runAllShards(
            args.report_dir,
            args.max_files_per_shard,
            args.summary,
            shardTimeout=args.shard_timeout,
            failOnTestFailure=args.fail_on_test_failure,
        )
    if args.files:
        shard = args.shard if args.shard is not None else 0
        report = runShard(
            files=list(args.files),
            label=args.label or "explicit",
            shard=shard,
            reportDir=args.report_dir,
            shardTimeout=args.shard_timeout,
        )
        return processExitCode(report, args.fail_on_test_failure)
    if args.shard is not None:
        shards = matrix.buildShards(
            matrix.unprotectedTestFiles(PROJECT_ROOT), args.max_files_per_shard
        )
        try:
            files = matrix.shardFilesFor(shards, args.shard)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        label = next(
            str(shard["label"]) for shard in shards if shard["shard"] == args.shard
        )
        report = runShard(
            files=files,
            label=args.label or label,
            shard=args.shard,
            reportDir=args.report_dir,
            shardTimeout=args.shard_timeout,
        )
        return processExitCode(report, args.fail_on_test_failure)
    parser.error("需要 --shard / --files / --all-shards / --aggregate 之一")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
