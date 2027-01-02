#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""夜间全量测试分片矩阵：受保护子集之外的测试文件按目录族分片。

PR 快层只跑 `scripts/ci/protected_tests.txt` 的受保护条目；本脚本负责把
`tests/` 下其余 `test_*.py` 按目录族（`tests/unit/<模块>`、`tests/integration` 等）
切成大小受控的分片，输出 GitHub Actions matrix JSON 与分片文件清单。

口径：
- 受保护条目取唯一读法 `neurova.core.ast_scan.protectedSubsetEntries()`；
- 全量枚举 `tests/**/test_*.py`，排除受保护条目后不重不漏；
- 超过单片上限的目录族按顺序均衡切分，其余目录族顺序装箱但不打散族内文件。

用法：
    python scripts/ci/nightly_full_test_matrix.py --github-output   # 写 $GITHUB_OUTPUT
    python scripts/ci/nightly_full_test_matrix.py --json           # 矩阵元数据 JSON
    python scripts/ci/nightly_full_test_matrix.py --shard 1        # 第 1 片文件清单
    python scripts/ci/nightly_full_test_matrix.py --summary        # 人读摘要
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Dict, Iterable, List

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from neurova.core.ast_scan import protectedSubsetEntries  # noqa: E402

PROTECTED_INDEX = "protected_tests.txt"
DEFAULT_MAX_FILES_PER_SHARD = 120


def discoverTestFiles(root: Path = PROJECT_ROOT) -> List[str]:
    """枚举 `tests/` 下全部 `test_*.py`（仓根相对 POSIX 路径，稳定排序）。"""
    base = Path(root)
    testsRoot = base / "tests"
    if not testsRoot.is_dir():
        return []
    return sorted(
        path.relative_to(base).as_posix()
        for path in testsRoot.rglob("test_*.py")
        if path.is_file()
    )


def readProtectedEntries(root: Path = PROJECT_ROOT) -> set:
    """受保护子集条目集合（唯一读法：剥注释与空行，不另写一份解析器）。"""
    return set(protectedSubsetEntries(Path(root), PROTECTED_INDEX))


def unprotectedTestFiles(root: Path = PROJECT_ROOT, protected: Iterable[str] | None = None) -> List[str]:
    """受保护子集之外的测试文件（全量 − 受保护）。"""
    excluded = set(protected) if protected is not None else readProtectedEntries(root)
    return [entry for entry in discoverTestFiles(root) if entry not in excluded]


def familyOf(relativePath: str) -> str:
    """目录族：`tests/unit/<模块>`、`tests/<目录>`，直接挂根时退回 `tests/unit` / `tests`。"""
    parts = relativePath.replace("\\", "/").split("/")
    if not parts or parts[0] != "tests":
        return parts[0] if parts and parts[0] else "tests"
    if len(parts) >= 4 and parts[1] == "unit":
        return f"tests/unit/{parts[2]}"
    if len(parts) >= 3:
        return f"tests/{parts[1]}"
    return "tests"


def groupByFamily(files: Iterable[str]) -> Dict[str, List[str]]:
    """按目录族分组；族与族内文件均稳定排序。"""
    grouped: Dict[str, List[str]] = {}
    for entry in sorted(files):
        grouped.setdefault(familyOf(entry), []).append(entry)
    return {family: grouped[family] for family in sorted(grouped)}


def _familyChunks(grouped: Dict[str, List[str]], maxFilesPerShard: int) -> List[Dict[str, object]]:
    chunks: List[Dict[str, object]] = []
    for family, members in grouped.items():
        if len(members) <= maxFilesPerShard:
            chunks.append({"label": family, "families": [family], "files": list(members)})
            continue
        chunkCount = math.ceil(len(members) / maxFilesPerShard)
        chunkSize = math.ceil(len(members) / chunkCount)
        for index in range(chunkCount):
            part = members[index * chunkSize:(index + 1) * chunkSize]
            if not part:
                continue
            chunks.append({
                "label": f"{family}#{index + 1}",
                "families": [family],
                "files": part,
            })
    return chunks


def buildShards(files: Iterable[str], maxFilesPerShard: int = DEFAULT_MAX_FILES_PER_SHARD) -> List[Dict[str, object]]:
    """把测试文件切成有序分片：并集等于输入，片间互斥，单片不超过上限。"""
    if maxFilesPerShard < 1:
        raise ValueError("maxFilesPerShard 必须 >= 1")
    grouped = groupByFamily(files)
    chunks = sorted(
        _familyChunks(grouped, maxFilesPerShard),
        key=lambda chunk: (-len(chunk["files"]), str(chunk["label"])),
    )
    rawShards: List[Dict[str, object]] = []
    for chunk in chunks:
        chunkFiles = list(chunk["files"])
        target = None
        for candidate in rawShards:
            if len(candidate["files"]) + len(chunkFiles) <= maxFilesPerShard:
                target = candidate
                break
        if target is None:
            target = {"labels": [], "families": [], "files": []}
            rawShards.append(target)
        target["labels"].append(str(chunk["label"]))
        for family in chunk["families"]:
            if family not in target["families"]:
                target["families"].append(family)
        target["files"].extend(chunkFiles)

    rawShards.sort(key=lambda raw: min(raw["files"]) if raw["files"] else "")
    shards: List[Dict[str, object]] = []
    for number, raw in enumerate(rawShards, 1):
        labels = raw["labels"]
        label = labels[0] if len(labels) == 1 else f"mixed-{number:02d}"
        shardFiles = list(raw["files"])
        shards.append({
            "shard": number,
            "label": label,
            "families": list(raw["families"]),
            "files": shardFiles,
            "count": len(shardFiles),
        })
    return shards


def matrixPayload(shards: List[Dict[str, object]]) -> Dict[str, object]:
    """GitHub Actions matrix（include 形态）：只带元数据，文件清单由 runner 复算。"""
    return {
        "include": [
            {
                "shard": shard["shard"],
                "label": shard["label"],
                "count": shard["count"],
                "families": shard["families"],
            }
            for shard in shards
        ]
    }


def formatGithubOutput(shards: List[Dict[str, object]]) -> List[str]:
    """`$GITHUB_OUTPUT` 行：每行一个 `key=value`，矩阵 JSON 压成单行。"""
    payload = json.dumps(matrixPayload(shards), separators=(",", ":"), ensure_ascii=False)
    total = sum(int(shard["count"]) for shard in shards)
    return [
        f"matrix={payload}",
        f"shardCount={len(shards)}",
        f"totalFiles={total}",
    ]


def shardFilesFor(shards: List[Dict[str, object]], number: int) -> List[str]:
    for shard in shards:
        if shard["shard"] == number:
            return list(shard["files"])
    raise ValueError(f"分片 {number} 不存在（共 {len(shards)} 片）")


def summaryLines(root: Path = PROJECT_ROOT, maxFilesPerShard: int = DEFAULT_MAX_FILES_PER_SHARD) -> List[str]:
    allFiles = discoverTestFiles(root)
    protected = readProtectedEntries(root)
    unprotected = unprotectedTestFiles(root, protected)
    shards = buildShards(unprotected, maxFilesPerShard)
    lines = [
        f"tests/ 下 test_*.py：{len(allFiles)} 个",
        f"受保护子集（排除）：{len(protected)} 个",
        f"夜间全量覆盖：{len(unprotected)} 个",
        f"分片数：{len(shards)}（每片上限 {maxFilesPerShard} 个文件）",
    ]
    for shard in shards:
        families = ",".join(shard["families"])
        lines.append(f"  shard {shard['shard']:02d}  {shard['label']}  {shard['count']} 个文件  [{families}]")
    return lines


def main(argv: List[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="夜间全量测试分片矩阵（受保护子集之外）")
    parser.add_argument("--root", type=Path, default=PROJECT_ROOT, help="仓库根（默认当前仓库）")
    parser.add_argument("--max-files-per-shard", type=int, default=DEFAULT_MAX_FILES_PER_SHARD)
    parser.add_argument("--github-output", action="store_true", help="输出 $GITHUB_OUTPUT 行")
    parser.add_argument("--json", action="store_true", help="输出矩阵 JSON")
    parser.add_argument("--shard", type=int, default=0, help="输出指定分片的文件清单（逐行）")
    parser.add_argument("--summary", action="store_true", help="输出人读摘要（默认）")
    args = parser.parse_args(argv)
    if args.max_files_per_shard < 1:
        parser.error("--max-files-per-shard 必须 >= 1")
    root = args.root.resolve()
    unprotected = unprotectedTestFiles(root)
    shards = buildShards(unprotected, args.max_files_per_shard)
    if args.github_output:
        print("\n".join(formatGithubOutput(shards)))
        return 0
    if args.json:
        print(json.dumps(matrixPayload(shards), ensure_ascii=False, indent=2))
        return 0
    if args.shard:
        try:
            entries = shardFilesFor(shards, args.shard)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        for entry in entries:
            print(entry)
        return 0
    print("\n".join(summaryLines(root, args.max_files_per_shard)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
