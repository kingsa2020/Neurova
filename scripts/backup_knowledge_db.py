# -*- coding: utf-8 -*-
"""知识事实库离线备份（sqlite3 backup API）。

AH-6 E1 的迁移回退前提：v61 之后旧二进制拒开，回退只能恢复备份。
本脚本不自动跑；迁移/升级前在停写窗口手工执行：

    python scripts/backup_knowledge_db.py --source data/knowledge/knowledge_facts.db \
        --output data/knowledge/knowledge_facts.pre_v61.db

只读源库（sqlite3 backup 是页级一致快照，不阻塞读；仍建议停写）。
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path


def backup(source: Path, output: Path) -> None:
    if not source.exists():
        raise SystemExit("源库不存在: %s" % source)
    output.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source))
    try:
        dst = sqlite3.connect(str(output))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    print("backup ok: %s -> %s (%d bytes)" % (source, output, output.stat().st_size))


def main() -> int:
    parser = argparse.ArgumentParser(description="知识事实库 sqlite3 一致性备份")
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    backup(Path(args.source), Path(args.output))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
