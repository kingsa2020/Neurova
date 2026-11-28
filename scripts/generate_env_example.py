#!/usr/bin/env python3
"""从环境变量注册表生成或校验 .env.example。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from neurova.core.atomic_io import atomic_write_text  # noqa: E402
from neurova.core.env_registry import renderEnvExample  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="生成或校验 .env.example")
    parser.add_argument("--check", action="store_true", help="只校验，不写文件")
    parser.add_argument("--path", type=Path, default=ROOT / ".env.example", help="目标文件路径")
    args = parser.parse_args()
    rendered = renderEnvExample()
    if args.check:
        current = args.path.read_text(encoding="utf-8") if args.path.exists() else ""
        if current != rendered:
            print(f"环境变量示例漂移: {args.path}", file=sys.stderr)
            return 1
        print("环境变量示例与注册表一致")
        return 0
    atomic_write_text(args.path, rendered)
    print(f"已生成环境变量示例: {args.path}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
