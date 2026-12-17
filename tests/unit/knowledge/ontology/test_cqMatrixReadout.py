# -*- coding: utf-8 -*-
"""CQ 追溯现值读数面（名册＋探针＋端点）：撤前端静态表的服务端供数。

页面 CQ 表的数据形态（照 default-off 读数面先例）：
- 元数据（cqId/question/actor/priority/query/testId）照抄唯一事实源
  docs/specs/2026-11-05-ontology-cq.md 的追溯矩阵，对拍判据钉"第二份抄本不许漂移"；
- status **不抄文档票面**——specs 的 status 列是计划态（人管），名册的 status 由
  探针查产品面符号（端点处理函数、引擎方法、REST 参数签名）给现值，接线/退役
  自动翻转。CQ-10（asOf/knownAt REST 参数）是它的活证：签名里参数出现的那天，
  现值自动转 implemented，同时提醒把 specs 票面同步转正；
- 端点 GET /knowledge/ontology/cq-matrix 登录可读（能力现值不是配置面，
  与 default-off 的管理员门不同门）。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
CQ_DOC = REPO_ROOT / "docs" / "specs" / "2026-11-05-ontology-cq.md"

_ROW = re.compile(
    r"^\|\s*(?P<cq_id>CQ-\d+)\s*\|\s*(?P<question>[^|]+)\|\s*(?P<actor>[^|]+)\|"
    r"\s*(?P<priority>[^|]+)\|\s*(?P<query>[^|]*)\|\s*(?P<test_id>[^|]*)\|"
    r"\s*(?P<status>[^|]+)\|", re.MULTILINE)


def _docRows() -> dict:
    text = CQ_DOC.read_text(encoding="utf-8")
    rows = {}
    for match in _ROW.finditer(text):
        row = {k: v.strip() for k, v in match.groupdict().items()}
        rows[row["cq_id"]] = row
    return rows


def _normalize(text: str) -> str:
    """query 列对拍用：剥显示修饰（反引号/空白/逗号）。

    名册的 query 是面向显示的转写——允许比文档票面多注解（如 CQ-10 的
    「REST 参数未接线」）、也可能丢过文档里的逗号；故判据是规范化后的
    文档文本为名册文本的**前缀**，主干抄错/抄漏当场红。
    """
    return re.sub(r"[`,\s，()（）]", "", text.replace("／", "/"))


def test_registryMetadataMatchesSpecDocRowByRow():
    """名册元数据与 specs 表逐行对拍——第二份抄本漂移当场红。"""
    from neurova.knowledge.ontology.cq_matrix import CQ_TRACE_ROWS

    docRows = _docRows()
    assert len(docRows) == len(CQ_TRACE_ROWS), "specs 追溯矩阵行数应与名册一致"
    assert {row.cqId for row in CQ_TRACE_ROWS} == set(docRows), "名册与 specs 的 CQ 全集不一致"
    for row in CQ_TRACE_ROWS:
        doc = docRows[row.cqId]
        assert row.question == doc["question"], row.cqId
        assert row.actor == doc["actor"], row.cqId
        assert row.priority == doc["priority"], row.cqId
        # testId 是追溯键，逐字对拍（含 ::类名段）
        assert row.testId == doc["test_id"], row.cqId
        # query 主干对拍（显示注解不进判据）
        normalizedDoc = _normalize(doc["query"])
        normalizedRow = _normalize(row.query)
        assert normalizedRow.startswith(normalizedDoc), \
            "%s 的 query 主干与 specs 不对齐：%r vs %r" % (row.cqId, normalizedRow, normalizedDoc)


def test_probeStatusesMatchProductFace():
    """探针现值与产品面事实对拍——status 不是抄来的。"""
    from neurova.knowledge.ontology.cq_matrix import cqTraceRows

    rows = {r["cqId"]: r["status"] for r in cqTraceRows()}
    implemented = {
        "CQ-01", "CQ-02", "CQ-03", "CQ-04", "CQ-05",
        "CQ-06", "CQ-07", "CQ-08", "CQ-09", "CQ-10", "CQ-11", "CQ-12",
        "CQ-13", "CQ-14", "CQ-15", "CQ-16", "CQ-17", "CQ-18", "CQ-19", "CQ-20", "CQ-21", "CQ-22", "CQ-23", "CQ-24", "CQ-25",
        "CQ-26", "CQ-27", "CQ-28", "CQ-29",
        "CQ-30", "CQ-31", "CQ-32", "CQ-33", "CQ-34",
    }
    for cqId in sorted(implemented):
        assert rows[cqId] == "implemented", cqId
    # CQ-10 已随 W0-1 转正（specs/2026-11-12 §2）：accessQuery 签名含 asOf/knownAt，
    # MCP ontology_query 同名参数透传，非法时间显式 4xx——探针现值自动 implemented。
    # CQ-12 随 W2 转正（specs/2026-11-12 §4）：函数层登记/引擎/MCP/REST 四符号在册。


def test_autoAccuracyMergesOnlyMeasuredCq(tmp_path):
    """O1：自动 oracle 覆盖 CQ-02/03/06/07/10/19/22/24/32，其余无数据行保持 unevidenced。"""
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore
    from neurova.knowledge.ontology.cq_matrix import cqTraceRowsWithAccuracy

    class _Engine:
        def __init__(self, subjectKey):
            self._subjectKey = subjectKey

        def transitiveClosure(self, agentId, predicate, tenantId="default"):
            return [(self._subjectKey, "B")]

        def rules(self, tenantId="default"):
            return []

    store = KnowledgeFactStore(str(tmp_path / "cq_auto.db"))
    key = store.upsertSubject("default", "A")
    store.upsertFact("default", key, "p", "B", "A p B")

    rows = cqTraceRowsWithAccuracy(store, _Engine(key))

    cq03 = next(row for row in rows if row["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["accuracy"] == 1.0
    measuredCqs = ("CQ-02", "CQ-03", "CQ-06", "CQ-07", "CQ-10", "CQ-19", "CQ-22", "CQ-24", "CQ-32")
    for cqId in measuredCqs:
        row = next(item for item in rows if item["cqId"] == cqId)
        assert row["accuracyState"] == "measured", cqId
    assert all(
        row["accuracyState"] == "unevidenced"
        for row in rows if row["cqId"] not in measuredCqs
    )
    store.close()


def testEndpointWithAccuracyMergesCq03(tmp_path, monkeypatch):
    """端点显式 `with_accuracy=true` 时 CQ-03 转 measured；默认关不读全局库。"""
    from neurova.api.endpoints.knowledge_observability import getCqMatrix
    from neurova.knowledge.foundation.knowledge_facts import KnowledgeFactStore

    store = KnowledgeFactStore(str(tmp_path / "cq_endpoint.db"))
    key = store.upsertSubject("default", "A")
    store.upsertFact("default", key, "p", "B", "A p B")
    monkeypatch.setattr(
        "neurova.knowledge.foundation.get_knowledge_fact_store", lambda: store
    )

    result = asyncio.run(
        getCqMatrix({"role": "user", "tenant_id": "default"},
                    with_accuracy=True, agent_id="default")
    )

    cq03 = next(row for row in result["data"]["items"] if row["cqId"] == "CQ-03")
    assert cq03["accuracyState"] == "measured"
    assert cq03["accuracy"] == 1.0
    store.close()


def test_accuracyFieldsDefaultUnevidenced():
    """O1：expected/accuracy/accuracy_state 字段存在；无期望答案时如实标 unevidenced。"""
    from neurova.knowledge.ontology.cq_matrix import cqTraceRows

    rows = cqTraceRows()
    assert rows
    for row in rows:
        assert row["expected"] == "", row["cqId"]
        assert row["accuracy"] is None, row["cqId"]
        assert row["accuracyState"] == "unevidenced", row["cqId"]


def test_statusVocabularyClosed():
    """status 闭集与 specs 票面词汇一致。"""
    from neurova.knowledge.ontology.cq_matrix import cqTraceRows

    allowed = {"implemented", "planned", "partial"}
    for row in cqTraceRows():
        assert row["status"] in allowed, "%s 的 status %r 不在闭集内" % (row["cqId"], row["status"])


def test_referencedTestFilesExistZeroOrphan():
    """名册 testId 指向的测试文件必须真实在仓（与 specs 孤儿守卫同判据）。"""
    from neurova.knowledge.ontology.cq_matrix import CQ_TRACE_ROWS

    missing = []
    for row in CQ_TRACE_ROWS:
        path = row.testId.split("::")[0]
        if not path:
            missing.append("%s → 空 testId" % row.cqId)
        elif not (REPO_ROOT / path).exists():
            missing.append("%s → %s" % (row.cqId, row.testId))
    assert missing == [], "孤儿追溯：%s" % missing


def test_readoutRowsExposeDisplayFields():
    """读数行带全显示字段；不回探针/模块等工程内部（页面不是工程面板）。"""
    from neurova.knowledge.ontology.cq_matrix import cqTraceRows

    rows = cqTraceRows()
    assert len(rows) == len(_docRows())
    for row in rows:
        assert set(row) == {
            "cqId", "question", "actor", "priority", "query", "testId", "status",
            "expected", "accuracy", "accuracyState", "accuracyBasis", "simulated",
        }
        assert row["simulated"] is False, "生产读面不得混入模拟行"
        assert row["question"] and row["query"] and row["testId"]


def test_endpointReadingsShapeAndGate():
    """端点登录可读（能力现值不是配置面，非 admin 也要拿得到全表）。"""
    from neurova.api.endpoints.knowledge_observability import getCqMatrix

    result = asyncio.run(getCqMatrix({"role": "user", "tenant_id": "default"}))
    assert result["code"] == 0
    items = result["data"]["items"]
    assert len(items) == len(_docRows())
    assert {item["cqId"] for item in items} == set(_docRows())
