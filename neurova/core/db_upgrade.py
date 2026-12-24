# -*- coding: utf-8 -*-
"""安装新版后的数据库自动升级（1.0.0 → 1.0.1-beta1 起）。

安装新版（升级覆盖安装）后，数据根里的旧数据库可能落后于当前代码的 schema。
本模块负责「检测数据版本 → 应用未执行的迁移」：

1. 数据根（`NEUROVA_DATA_DIR` 或仓库 `data/`）下写版本标记
   `.db_upgrade_state.json`（记录上次完成升级的 app 版本）。
   标记与当前 `neurova.__version__` 相同时直接快路径跳过；
2. 标记缺失或不匹配时扫描已知库文件：
   - 版本域库：读 `PRAGMA user_version`，低于 `db_migration.latest_version(domain)`
     则经 `db_migration.migrate(conn, domain)` 应用迁移链（幂等、防降级）；
   - 共享库 steps 域（users.db 的 memory_media_links）：探测表缺失时走
     `apply_domain_steps` 幂等补表；
3. 升级成功后写回标记；失败如实记入 errors 且不写标记（下次启动重试）。

只覆盖 1.0.0 → 1.0.1-beta1 发生变更的域；库文件不存在的直接跳过
（新库由各模块首启自建时会自动跑完整迁移链）。

用法：
    python -m neurova.core.db_upgrade                 # 默认数据根
    python -m neurova.core.db_upgrade --data-dir DIR --dry-run
"""

from __future__ import annotations

import argparse
import importlib
import json
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.data_root import get_data_root
from neurova.core.db_migration import (
    apply_domain_steps,
    latest_version,
    migrate,
)
from neurova.core.logger import get_logger

logger = get_logger(__name__)

#: 数据根下的升级版本标记文件
MARKER_FILE = ".db_upgrade_state.json"

#: 归档/备份目录不参与升级（动了会污染备份语义）
_EXCLUDED_DIR_PARTS = frozenset({"archive", "backup", "backups"})


@dataclass(frozen=True)
class _UpgradeTarget:
    domain: str
    module: str
    patterns: Tuple[str, ...]
    mode: str = "version"  # "version"（PRAGMA user_version 驱动）| "steps"（apply_domain_steps）
    probe_table: str = ""


#: 1.0.0 → 1.0.1-beta1 之间发生 schema 变更的迁移域 → 数据根下相对 glob。
#: 新域（1.0.0 无对应库文件）的库由新模块首启自建，glob 未命中即跳过。
_UPGRADE_TARGETS: Tuple[_UpgradeTarget, ...] = (
    # memory 域（正文持久库，按 agent 目录分布）：v10 → v17
    _UpgradeTarget(
        "memory",
        "neurova.cognitive_layers.memory_layer.manager_storage",
        ("**/neurova_memories_persist.db",),
    ),
    # 记忆主库（memory.db）：新域 memory_emotions
    _UpgradeTarget(
        "memory_emotions",
        "neurova.cognitive_layers.memory_layer.modules.emotion_module",
        ("**/memory/memory.db",),
    ),
    _UpgradeTarget(
        "memory_llm_ledger",
        "neurova.cognitive_layers.memory_layer.llm_request_ledger",
        ("memory/llm_ledger.db",),
    ),
    _UpgradeTarget(
        "memory_operations",
        "neurova.cognitive_layers.memory_layer.memory_operation_log",
        ("memory/memory_operations.db",),
    ),
    _UpgradeTarget(
        "memory_recall_traces",
        "neurova.cognitive_layers.memory_layer.recall_trace_store",
        ("memory/recall_traces.db",),
    ),
    _UpgradeTarget(
        "meta_ledger",
        "neurova.cognitive_layers.meta_cognition_layer.ledger",
        ("metacognition.db",),
    ),
    _UpgradeTarget(
        "memory_assets",
        "neurova.core.memory_asset_store",
        ("memory_assets.db",),
    ),
    _UpgradeTarget(
        "llm_credential_blocks",
        "neurova.llm.credentials.blocks",
        ("llm_credential_blocks.db",),
    ),
    _UpgradeTarget(
        "evolution_jobs",
        "neurova.evolution.job_queue",
        ("evolution/jobs.db",),
    ),
    _UpgradeTarget(
        "knowledge_evaluation",
        "neurova.knowledge.evaluation.retrieval_benchmark",
        ("knowledge/knowledge_evaluation.db",),
    ),
    _UpgradeTarget(
        "pending_memories",
        "neurova.memory.pending_memory",
        ("memory_pending/pending_memories.db",),
    ),
    _UpgradeTarget(
        "dependency_graph",
        "neurova.cognitive_layers.memory_layer.dependency_graph",
        ("**/dependency_graph.db",),
    ),
    # users.db 多域共用：memory_media_links 走 apply_domain_steps（不写 user_version）
    _UpgradeTarget(
        "memory_media_links",
        "neurova.core.memory_media_links",
        ("users.db",),
        mode="steps",
        probe_table="memory_media_links",
    ),
)

_domains_registered = False


def current_app_version() -> str:
    from neurova import __version__

    return str(__version__)


def _resolve_root(data_root: Optional[Any] = None) -> Path:
    if data_root is None:
        return get_data_root()
    return Path(data_root).expanduser().resolve()


def _ensure_domains_registered() -> None:
    """导入注册模块（register_migration 在 import 期执行），让迁移链就位。"""
    global _domains_registered
    if _domains_registered:
        return
    for target in _UPGRADE_TARGETS:
        importlib.import_module(target.module)
    _domains_registered = True


def _iter_target_files(root: Path, target: _UpgradeTarget) -> List[Path]:
    seen = set()
    files: List[Path] = []
    for pattern in target.patterns:
        for path in root.glob(pattern):
            if not path.is_file():
                continue
            try:
                rel_parts = set(path.relative_to(root).parts)
            except ValueError:
                continue
            if rel_parts & _EXCLUDED_DIR_PARTS:
                continue
            key = str(path.resolve())
            if key in seen:
                continue
            seen.add(key)
            files.append(path)
    return sorted(files)


def _read_user_version(path: Path) -> int:
    conn = sqlite3.connect(str(path))
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _has_table(path: Path, table: str) -> bool:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (table,)
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def plan_upgrade(data_root: Optional[Any] = None) -> Dict[str, Any]:
    """只检测不修改：返回待升级的库文件清单（版本域 → 当前/目标版本）。"""
    root = _resolve_root(data_root)
    _ensure_domains_registered()
    pending: List[Dict[str, Any]] = []
    checked = 0
    if root.is_dir():
        for target in _UPGRADE_TARGETS:
            target_version = latest_version(target.domain)
            for path in _iter_target_files(root, target):
                checked += 1
                if target.mode == "steps":
                    if _has_table(path, target.probe_table):
                        continue
                    pending.append(
                        {
                            "domain": target.domain,
                            "path": str(path),
                            "from": None,
                            "to": target_version,
                            "mode": "steps",
                        }
                    )
                    continue
                current = _read_user_version(path)
                if current > target_version:
                    pending.append(
                        {
                            "domain": target.domain,
                            "path": str(path),
                            "from": current,
                            "to": target_version,
                            "mode": "downgrade",
                        }
                    )
                elif current < target_version:
                    pending.append(
                        {
                            "domain": target.domain,
                            "path": str(path),
                            "from": current,
                            "to": target_version,
                            "mode": "version",
                        }
                    )
    return {
        "data_root": str(root),
        "app_version": current_app_version(),
        "checked": checked,
        "pending": pending,
    }


def _marker_matches(root: Path) -> bool:
    try:
        state = json.loads((root / MARKER_FILE).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 标记缺失/损坏一律视作未升级
        return False
    return state.get("app_version") == current_app_version()


def _write_marker(root: Path, report: Dict[str, Any]) -> None:
    payload = {
        "app_version": report["app_version"],
        "upgraded_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "applied": len(report["applied"]),
    }
    (root / MARKER_FILE).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def upgrade_databases(
    data_root: Optional[Any] = None, dry_run: bool = False
) -> Dict[str, Any]:
    """检测并升级数据根下的数据库；dry_run 只出报告不动库。"""
    root = _resolve_root(data_root)
    plan = plan_upgrade(root)
    report: Dict[str, Any] = {
        "data_root": plan["data_root"],
        "app_version": plan["app_version"],
        "checked": plan["checked"],
        "pending": plan["pending"],
        "applied": [],
        "errors": [],
        "dry_run": bool(dry_run),
    }
    if dry_run:
        return report
    for item in plan["pending"]:
        if item.get("mode") == "downgrade":
            report["errors"].append(
                {
                    **item,
                    "error": (
                        f"SchemaVersionError: 库 user_version={item['from']} 高于迁移链"
                        f" 最新版 {item['to']}（疑似旧代码打开新 schema 库，拒绝降级）"
                    ),
                }
            )
            continue
        conn = None
        try:
            conn = sqlite3.connect(item["path"])
            if item["mode"] == "steps":
                apply_domain_steps(conn, item["domain"])
            else:
                migrate(conn, item["domain"])
            conn.commit()
            report["applied"].append(item)
        except Exception as exc:  # noqa: BLE001 - 逐库记录，失败不吞
            logger.warning(
                "DB upgrade failed: %s (%s): %s",
                item["domain"],
                item["path"],
                exc,
            )
            report["errors"].append(
                {**item, "error": f"{type(exc).__name__}: {exc}"}
            )
        finally:
            if conn is not None:
                conn.close()
    if not report["errors"] and root.is_dir():
        _write_marker(root, report)
    return report


def ensure_data_upgraded(data_root: Optional[Any] = None) -> Dict[str, Any]:
    """启动时调用：数据版本标记命中当前版本则快路径跳过，否则跑升级。"""
    root = _resolve_root(data_root)
    if root.is_dir() and _marker_matches(root):
        return {"skipped": True, "data_root": str(root), "app_version": current_app_version()}
    report = upgrade_databases(root)
    report["skipped"] = False
    return report


def _format_report(report: Dict[str, Any]) -> str:
    lines = [
        f"[db_upgrade] data_root={report['data_root']} app_version={report['app_version']} "
        f"checked={report['checked']} pending={len(report['pending'])} "
        f"applied={len(report['applied'])} errors={len(report['errors'])}"
    ]
    for item in report["applied"]:
        lines.append(
            f"  applied {item['domain']}: {item['path']} ({item['from']} → {item['to']})"
        )
    for item in report["errors"]:
        lines.append(f"  error   {item['domain']}: {item['path']} :: {item['error']}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Neurova 数据库升级（检测数据版本并应用迁移）")
    parser.add_argument("--data-dir", default=None, help="数据根（默认 NEUROVA_DATA_DIR 或仓库 data/）")
    parser.add_argument("--dry-run", action="store_true", help="只检测，不改库、不写标记")
    parser.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = parser.parse_args(argv)
    try:
        report = upgrade_databases(args.data_dir, dry_run=args.dry_run)
    except Exception as exc:  # noqa: BLE001 - 顶层入口如实退出
        print(f"[db_upgrade] 失败: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_report(report))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
