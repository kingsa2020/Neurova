# -*- coding: utf-8 -*-
"""随镜像发运的模型资产完整性校验（Git LFS 指针 fail-fast）。

背景：embedding 权重由 Git LFS 管理；未拉取 LFS 的构建会拿到 133 字节指针文本，
`docker build` 仍成功，直到容器运行初期才静默降级 TF-IDF。构建期必须在
COPY 之后立刻拒绝指针/过小资产，避免把坏权重带进镜像。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Iterable, List, Sequence

LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"
LFS_POINTER_PREFIX_TEXT = LFS_POINTER_PREFIX.decode("ascii")
MIN_MODEL_BYTES = 1024 * 1024
DEFAULT_MODEL_ASSETS = ("models/embedding/bge-small-zh-v1.5/model.onnx",)


def isLfsPointer(data: bytes) -> bool:
    """前 128 字节以 LFS pointer 头起始即判为指针。"""
    return data[:128].lstrip().startswith(LFS_POINTER_PREFIX)


def validateModelAssets(root: Path, relativePaths: Iterable[str]) -> List[str]:
    """返回问题列表；空列表表示资产全部为真实权重。"""
    problems: List[str] = []
    for relative in relativePaths:
        target = root / relative
        if not target.is_file():
            problems.append(f"模型资产不存在: {relative}")
            continue
        size = target.stat().st_size
        try:
            with target.open("rb") as handle:
                head = handle.read(128)
        except OSError as exc:
            problems.append(f"模型资产不可读: {relative}: {exc}")
            continue
        if isLfsPointer(head):
            problems.append(
                f"模型资产仍是 Git LFS 指针（{size} 字节）: {relative}；"
                "请开启 checkout lfs 或先执行 git lfs pull"
            )
        elif size < MIN_MODEL_BYTES:
            problems.append(
                f"模型资产过小（{size} < {MIN_MODEL_BYTES} 字节），疑似未拉取完整权重: {relative}"
            )
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验模型资产非 LFS 指针且体积完整")
    parser.add_argument(
        "--root", type=Path, default=Path("."), help="仓库根/镜像内 /app 目录"
    )
    parser.add_argument(
        "paths",
        nargs="*",
        default=list(DEFAULT_MODEL_ASSETS),
        help="相对 root 的模型资产路径（默认校验 bge-small-zh-v1.5/model.onnx）",
    )
    args = parser.parse_args(argv)
    problems = validateModelAssets(args.root, args.paths)
    if problems:
        for problem in problems:
            print(f"[asset-integrity] ERROR: {problem}", file=sys.stderr)
        return 1
    print(f"[asset-integrity] OK: {len(args.paths)} 个模型资产均为真实权重")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())