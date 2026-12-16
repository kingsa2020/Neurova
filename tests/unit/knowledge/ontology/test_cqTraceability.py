# -*- coding: utf-8 -*-
"""B9 L0 范围层（升级计划 §12.1）：CQ 目录的需求追溯判据。

每条 P1 CQ 必须有查询与测试，测试文件必须真实存在——追溯矩阵零孤儿、
零无测试 P1。CQ 文件是唯一事实源：docs/specs/2026-11-05-ontology-cq.md。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
CQ_DOC = REPO_ROOT / "docs" / "specs" / "2026-11-05-ontology-cq.md"

_ROW = re.compile(
    r"^\|\s*(?P<cq_id>CQ-\d+)\s*\|\s*(?P<question>[^|]+)\|\s*(?P<actor>[^|]+)\|"
    r"\s*(?P<priority>[^|]+)\|\s*(?P<query>[^|]*)\|\s*(?P<test_id>[^|]*)\|"
    r"\s*(?P<status>[^|]+)\|", re.MULTILINE)


def _rows() -> list:
    text = CQ_DOC.read_text(encoding="utf-8")
    rows = []
    for match in _ROW.finditer(text):
        row = {k: v.strip() for k, v in match.groupdict().items()}
        if set(row["priority"].lower() for _ in [0]) and row["priority"]:
            row["priority"] = row["priority"].strip()
        rows.append(row)
    return rows


def test_cqDocExistsAndHasTable():
    assert CQ_DOC.exists(), "CQ 目录文件是 L0 的唯一事实源"
    rows = _rows()
    assert len(rows) >= 5, "CQ 表至少覆盖五条能力问题，收到 %d" % len(rows)


def test_cqIdsUnique():
    ids = [r["cq_id"] for r in _rows()]
    assert len(ids) == len(set(ids)), "CQ id 重复：%s" % ids


def test_everyP1CqHasQueryAndTest():
    """P1 CQ 100% 有查询与测试——没有追溯的能力问题不进 P1。"""
    p1 = [r for r in _rows() if r["priority"].upper() == "P1"]
    assert p1, "至少要有一条 P1 CQ"
    for row in p1:
        assert row["query"], "%s 缺查询" % row["cq_id"]
        assert row["test_id"], "%s 缺测试" % row["cq_id"]


def test_referencedTestFilesExistZeroOrphan():
    """追溯零孤儿：implemented/partial 的 CQ 引用的测试文件必须真实在仓内。

    planned 是前向引用（测试随工作包落地），不在孤儿判据内——
    但它的 test_id 仍不得为空（追溯链先立，码后到）。
    """
    missing = []
    for row in _rows():
        testId = row["test_id"]
        if not testId:
            continue
        if row["status"].lower() not in ("implemented", "partial"):
            continue
        path = testId.split("::")[0]
        if not (REPO_ROOT / path).exists():
            missing.append("%s → %s" % (row["cq_id"], testId))
    assert missing == [], "孤儿追溯（测试文件不存在）：%s" % missing


def test_statusVocabularyClosed():
    allowed = {"implemented", "planned", "partial"}
    for row in _rows():
        assert row["status"].lower() in allowed, \
            "%s 的 status %r 不在闭集内" % (row["cq_id"], row["status"])


_ACCURACY_ROW = re.compile(
    r"^\|\s*(?P<cq_id>CQ-\d+)\s*\|(?:[^|]*\|){6}\s*(?P<expected>[^|]*)\|"
    r"\s*(?P<accuracy_state>[^|]+)\|\s*$", re.MULTILINE)


def test_accuracyColumnsMatchMeasuredOracles():
    """O1 V1 已收口原 25/25 生产 oracle：静态列不得再退化；新增 AL 行先 unevidenced。

    与 `cq_matrix.cqTraceRowsWithAccuracy` 的动态读数分列：规格表是文档面，
    既有的原 25 条 CQ 均已补独立 oracle（提交 06d74ca87 起），静态列应如实写
    measured 与 oracle 口径；AK-26..29 新增行如实写 oracle 口径、accuracy_state
    先 unevidenced（不凑 measured 数字）。
    """
    text = CQ_DOC.read_text(encoding="utf-8")
    rows = {
        m.group("cq_id"): {
            "expected": m.group("expected").strip(),
            "accuracy_state": m.group("accuracy_state").strip(),
        }
        for m in _ACCURACY_ROW.finditer(text)
    }
    original = {"CQ-%02d" % i for i in range(1, 26)}
    assert len(rows) >= 25, "规格表应解析出至少 25 行含 expected/accuracy_state 的 CQ"
    assert original <= set(rows), "原 25 条 CQ 不得缺失：%s" % sorted(original - set(rows))
    notMeasured = [
        "%s(expected=%r, accuracy_state=%r)"
        % (cqId, row["expected"], row["accuracy_state"])
        for cqId, row in sorted(rows.items())
        if cqId in original
        and (row["accuracy_state"] != "measured" or row["expected"] in ("", "—"))
    ]
    assert notMeasured == [], (
        "以下原 25 条 CQ 的静态 expected/accuracy_state 仍是未回填态：\n"
        + "\n".join(notMeasured)
    )
    newRows = {cqId: row for cqId, row in rows.items() if cqId not in original}
    assert newRows, "AK-26..29 新增 CQ 行应进入规格表"
    assert all(row["expected"] not in ("", "—") for row in newRows.values()), (
        "新增 CQ 行必须写 oracle 口径 expected")
    assert all(row["accuracy_state"] in ("unevidenced", "measured")
               for row in newRows.values()), "新增 CQ accuracy_state 闭集"
