# -*- coding: utf-8 -*-
"""租户 SQL 静态守卫（specs/2026-12-31 §6.2，Batch 0）。

扫描 `neurova/**/*.py` 的 SQL 调用点：
- 字面量 SQL → `auditTenantSql`（与运行时 TenantConnection 同一实现）；违规必须命中基线；
- 动态 SQL 实参（变量/f-string/拼接）→ 逐调用点登记基线（无法静态证明即存量）；
- `sqlite3.connect(...)` 仅允许连接池/schema 基础设施模块。

基线 JSON（file+symbol+kind+count）是棘轮：实际命中必须与基线严格相等（stale 条目即红），
`ratchetCeiling == len(entries)`；迁移一批就销账并把 ceiling 调小。新违规必须改用
TenantConnection/TenantQueryBuilder 或补测试论证，不能悄悄加基线（CI 基线段拦截上调）。
"""

from __future__ import annotations

import ast
import collections
import functools
import json
import os
from pathlib import Path
from typing import Counter as CounterType, Dict, Tuple

from neurova.core.tenant_sql_audit import auditTenantSql

REPO = Path(__file__).resolve().parents[3]
NEUROVA_DIR = REPO / "neurova"
ALLOWLIST_PATH = Path(__file__).resolve().parent / "tenant_sql_allowlist.json"

TARGET_CALLS = ("execute", "executemany", "executescript", "queryReadOnly")
# 基础设施：连接池/审计/包装器自身，允许出现裸 execute/connect（安全边界本体）
EXEMPT_MODULES = {
    "neurova/core/tenant_db.py",
    "neurova/core/tenant_sql_audit.py",
    "neurova/core/tenant_registry.py",
    "neurova/core/tenant_repository.py",
    "neurova/core/connection_pool.py",
    "neurova/core/database.py",
}
# 新增连接拥有者（不在基线的裸 sqlite3.connect 即红）
CONNECTION_OWNER_ALLOWLIST = EXEMPT_MODULES | {
    "neurova/knowledge/foundation/knowledge_facts.py",
}


def _callName(node: ast.Call) -> str:
    return getattr(node.func, "attr", None) or getattr(node.func, "id", None) or ""


def _isSqliteConnect(node: ast.Call) -> bool:
    if _callName(node) != "connect":
        return False
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "sqlite3"
    )


def _sqlArgument(node: ast.Call) -> ast.AST | None:
    if node.args:
        return node.args[0]
    for kw in node.keywords:
        if kw.arg in ("sql", "query", "statement"):
            return kw.value
    return None


def _rel(path: Path) -> str:
    return path.relative_to(REPO).as_posix()


def scanSqlSites() -> CounterType[Tuple[str, str, str]]:
    """返回 {(file, symbol, kind): count}；kind ∈ {raw_connect, dynamic, const_sql}。"""
    hits: CounterType[Tuple[str, str, str]] = collections.Counter()
    for root, dirs, files in os.walk(NEUROVA_DIR):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for name in files:
            if not name.endswith(".py"):
                continue
            path = Path(root) / name
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if not any(token in text for token in ("execute", "sqlite3.connect", "queryReadOnly")):
                continue
            try:
                tree = ast.parse(text, filename=str(path))
            except SyntaxError:
                continue
            rel = _rel(path)
            if rel in EXEMPT_MODULES:
                continue
            stack: list = []

            def visit(node: ast.AST) -> None:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    stack.append(node.name)
                    for child in ast.iter_child_nodes(node):
                        visit(child)
                    stack.pop()
                    return
                if isinstance(node, ast.Call):
                    symbol = ".".join(stack) or "<module>"
                    if _isSqliteConnect(node):
                        if rel not in CONNECTION_OWNER_ALLOWLIST:
                            hits[(rel, symbol, "raw_connect")] += 1
                    elif _callName(node) in TARGET_CALLS:
                        sqlArg = _sqlArgument(node)
                        if isinstance(sqlArg, ast.Constant) and isinstance(sqlArg.value, str):
                            if auditTenantSql(sqlArg.value):
                                hits[(rel, symbol, "const_sql")] += 1
                        else:
                            hits[(rel, symbol, "dynamic")] += 1
                for child in ast.iter_child_nodes(node):
                    visit(child)

            visit(tree)
    return hits


@functools.lru_cache(maxsize=1)
def _baseline() -> Dict:
    return json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def _actual() -> CounterType[Tuple[str, str, str]]:
    return scanSqlSites()


def baselineCounter() -> CounterType[Tuple[str, str, str]]:
    counter: CounterType[Tuple[str, str, str]] = collections.Counter()
    for entry in _baseline()["entries"]:
        counter[(entry["file"], entry["symbol"], entry["kind"])] += int(entry.get("count", 1))
    return counter


def test_sqlGuardBaselineMatchesActualSites():
    actual = _actual()
    expected = baselineCounter()
    added = sorted(set(actual) - set(expected))
    removed = sorted(set(expected) - set(actual))
    assert not added, "新增未登记的 SQL 调用点/违规（必须走 TenantConnection/Builder）：%r" % added[:20]
    assert not removed, "基线有已消失的存量条目（迁移后请销账并下调 ratchetCeiling）：%r" % removed[:20]
    changed = sorted(key for key in actual if actual[key] != expected.get(key))
    assert not changed, "存量调用点数量变化（新增/减少都须更新基线并说明）：%r" % changed[:20]


def test_sqlGuardBaselineEntriesAreUniqueAndWellFormed():
    entries = _baseline()["entries"]
    keys = [(e["file"], e["symbol"], e["kind"]) for e in entries]
    assert len(keys) == len(set(keys)), "基线存在重复 (file,symbol,kind)"
    for entry in entries:
        assert entry["file"].startswith("neurova/")
        assert entry["kind"] in ("raw_connect", "dynamic", "const_sql")
        assert str(entry.get("reason", "")).strip(), "基线条目必须写理由"
        assert isinstance(entry.get("count", 1), int) and entry.get("count", 1) >= 1


def test_sqlGuardRatchetCeilingEqualsEntryCount():
    data = _baseline()
    assert data["schema"] == "neurova.tenantSqlAllowlist/v1"
    assert data["ratchetCeiling"] == len(data["entries"]), (
        "ratchetCeiling 必须等于条目数（只许随迁出销账同步调小；加条目须评审）"
    )


def test_auditAndGuardShareSingleImplementation():
    """合成违规必须被 auditTenantSql 判红（守卫自检，避免守卫恒绿）。"""
    assert auditTenantSql("SELECT * FROM knowledge_facts")[0].code == "missing_tenant_predicate"
    assert auditTenantSql("SELECT * FROM knowledge_facts WHERE tenant_id = :__tenantScope") == ()


if __name__ == "__main__":
    # 生成/刷新基线：python tests/unit/core/test_tenant_sql_guard.py --write
    import sys

    hits = scanSqlSites()
    entries = [
        {
            "file": file,
            "symbol": symbol,
            "kind": kind,
            "count": count,
            "ownerBatch": 0,
            "reason": "存量 SQL 调用点（Batch 0 基线；迁移 TenantConnection 后销账）",
        }
        for (file, symbol, kind), count in sorted(hits.items())
    ]
    payload = {
        "schema": "neurova.tenantSqlAllowlist/v1",
        "ratchetCeiling": len(entries),
        "entries": entries,
    }
    if "--write" in sys.argv:
        ALLOWLIST_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print("wrote", ALLOWLIST_PATH, "entries", len(entries))
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=1))