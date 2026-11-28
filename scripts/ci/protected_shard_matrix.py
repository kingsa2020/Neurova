#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CI_DIR.parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from neurova.core.ast_scan import protectedSubsetEntries  # noqa: E402


def shardNumbers(directory: Path = CI_DIR) -> list[int]:
    """从目录派生连续片号；空集、断号与等价数字重名都拒绝放行。"""
    numbers = []
    for path in directory.glob("protected_tests.*.txt"):
        match = re.fullmatch(r"protected_tests\.(\d+)\.txt", path.name)
        if match:
            numbers.append(int(match.group(1)))
    numbers.sort()
    if not numbers:
        raise ValueError("未找到受保护测试分片清单，不能派生 CI 矩阵")
    if len(numbers) != len(set(numbers)):
        raise ValueError(f"分片编号重复：{numbers}")
    if numbers != list(range(1, len(numbers) + 1)):
        raise ValueError(f"分片编号必须从 1 起连续：{numbers}")
    return numbers


def protectedShardIssues(root: Path = PROJECT_ROOT) -> list[tuple[str, str]]:
    """真判据：逐份清单检查存在、唯一、索引与分片并集，返回问题码与详情。"""
    directory = root / "scripts" / "ci"
    index = directory / "protected_tests.txt"
    issues: list[tuple[str, str]] = []
    try:
        shardNumbers(directory)
    except ValueError as exc:
        issues.append(("invalid-shard-numbers", str(exc)))
    shards = sorted(
        path for path in directory.glob("protected_tests.*.txt")
        if re.fullmatch(r"protected_tests\.(\d+)\.txt", path.name)
    )
    if not shards:
        issues.append(("no-shards", "scripts/ci/ 下没有受保护测试分片清单"))

    lists: list[tuple[str, list[str]]] = []
    for path in [index, *shards]:
        try:
            lists.append((path.name, protectedSubsetEntries(root, path.name)))
        except AssertionError as exc:
            issues.append(("unreadable-list", str(exc)))

    for name, entries in lists:
        seen = set()
        for entry in entries:
            if entry in seen:
                issues.append(("duplicate-entry", f"{name}: {entry}"))
            seen.add(entry)
            relative = Path(entry)
            if relative.is_absolute() or ".." in relative.parts:
                issues.append(("invalid-entry", f"{name}: {entry}"))
            elif not (root / entry).is_file():
                issues.append(("missing-file", entry))

    shardLocations: dict[str, list[str]] = {}
    for name, entries in lists:
        if name != index.name:
            for entry in entries:
                shardLocations.setdefault(entry, []).append(name)

    for entry, owners in shardLocations.items():
        if len(owners) > 1:
            issues.append(("duplicate-entry", f"{entry}: {', '.join(owners)}"))

    indexed = set(dict(lists).get(index.name, []))
    sharded = {entry for name, entries in lists if name != index.name for entry in entries}
    for entry in sorted(indexed - sharded):
        issues.append(("unsharded-entry", entry))
    for entry in sorted(sharded - indexed):
        issues.append(("unindexed-entry", entry))
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description="从受保护子集分片清单派生 CI 矩阵")
    parser.add_argument("--github-output", action="store_true")
    args = parser.parse_args()
    payload = json.dumps(shardNumbers(), separators=(",", ":"))
    print(f"shards={payload}" if args.github_output else payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
