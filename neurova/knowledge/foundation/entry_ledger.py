"""条目 ↔ 治理层的投影账本（工单 019b-2）。

只做一件事：把"`self._items` 现在长什么样"投影成治理层的现状——
缺的 admit、正文改了的开新行并取代旧行、没人认领的 retract。

**取代归冲突裁决，不归账本**：admit() 内部已经会对同一 (主体, 谓词) 上的新旧说法判
duplicate/contradicts 并按 policy_basis 取代旧行；账本若再补一次 supersede，同一对行
就被裁决两遍，第二遍必然撞上"取代只发生在 active 事实上"。账本只做裁决做不到的那件事——
按全集算认领关系（claims），把没有任何活条目认领的行 retract：**共享的事实不会被误撤**。

断言口径沿用 `reconcile._assertionFor`：同一条目的合成规则与对账/回填完全一致，
不然后面又要问"三个写入器为什么各数出一套"。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from neurova.core.content_identity import normalized_key
from neurova.core.logger import get_logger
from neurova.core.tenant_scope import resolve_tenant

from .admission import AdmissionRequest, productionAdmissionGate
from .reconcile import _assertionFor
from ..lifecycle import isRetrievable

logger = get_logger(__name__)


def _identity(item: Dict[str, Any]) -> Tuple[str, str]:
    kid = str(item.get("knowledge_id", "") or "")
    return kid, normalized_key(item.get("content") or "")


def _subjectLabel(item: Dict[str, Any], kid: str) -> str:
    return str(item.get("title", "") or "").strip() or ("untitled-" + kid)


class _ActiveNarrativeIndex:
    """单个 agent 的当前 active 叙述行查找表（sync/verify 共用单次批量扫描）。

    键=租户+content_key / 租户+object_term；同一键多行时保留 `activeNarrativeFacts`
    顺序（recorded_at,rowid）中最早的一行，与 `activeNarrativeFact` 原 SQL 的
    `ORDER BY recorded_at, rowid LIMIT 1` 口径一致。本类只做读缓存，不写库。
    """

    __slots__ = ("_byContent", "_byObject", "_nextOrder")

    def __init__(self, facts: Iterable[Dict[str, Any]]) -> None:
        self._byContent: Dict[Tuple[str, str], Tuple[int, Dict[str, Any]]] = {}
        self._byObject: Dict[Tuple[str, str], Tuple[int, Dict[str, Any]]] = {}
        self._nextOrder = 0
        for fact in facts:
            self.add(fact)

    def add(self, fact: Dict[str, Any]) -> None:
        order = self._nextOrder
        self._nextOrder += 1
        tenant = str(fact.get("tenant_id") or "default")
        contentKey = str(fact.get("content_key") or "")
        objectTerm = str(fact.get("object_term") or "")
        if contentKey:
            self._byContent.setdefault((tenant, contentKey), (order, fact))
        if objectTerm:
            self._byObject.setdefault((tenant, objectTerm), (order, fact))

    def find(self, tenantId: Any, contentKey: str) -> Optional[Dict[str, Any]]:
        tenant = str(tenantId or "default").strip()
        key = str(contentKey or "")
        if not key:
            return None
        candidates = []
        for mapping in (self._byContent, self._byObject):
            hit = mapping.get((tenant, key))
            if hit is not None:
                candidates.append(hit)
        if not candidates:
            return None
        return min(candidates, key=lambda pair: pair[0])[1]


class EntryLedger:
    def __init__(self, store: Any, gate: Any = None) -> None:
        self._store = store
        self._gate = gate or productionAdmissionGate(store, toolVersion="entry-ledger")

    # ── 投影 ──────────────────────────────────────────────────

    def syncFromEntries(self, itemsByAgent: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Any]:
        """把治理层对齐到条目集合。返回本轮动作与每条目的当前置信度。"""
        claims: set = set()
        confidences: Dict[str, Optional[float]] = {}
        mediums: Dict[str, str] = {}
        admitted = 0

        for agentId, items in itemsByAgent.items():
            # 启动期 123 条目逐条 activeNarrativeFact 实测 1.37s（每条一次扫索引+
            # 排序 SQL）；一次批量装载后内存查表，条数增长不再线性加重启动。
            activeIndex = _ActiveNarrativeIndex(self._store.activeNarrativeFacts(agentId))
            for item in items:
                kid, key = _identity(item)
                if not kid or not key:
                    continue  # 无内容身份的条目不参与去重与取代（004 口径）
                if not isRetrievable(item):
                    # 归档/过期条目不再主张事实；未被认领的旧行由收尾统一 retract。
                    continue
                tenantId = resolve_tenant(item)
                held = activeIndex.find(tenantId, key)
                if held:
                    claims.add(held["fact_id"])
                    # 源钟跟随（K-09）：条目重入库前移了源钟，治理行补齐（只前移不倒拨，
                    # 见 backfillSourceClock）——否则 held 早领分支永远停在首投时的钟。
                    self._store.backfillSourceClock(
                        held["fact_id"],
                        str(item.get("source_created_at") or "") or None,
                        str(item.get("source_modified_at") or "") or None,
                    )
                    confidences[kid] = held.get("confidence")
                    mediums[kid] = self._mediumOf(held["fact_id"])
                    continue
                receipt = self._gate.admit(
                    AdmissionRequest(
                        agentId=agentId, subjectLabel=_subjectLabel(item, kid),
                        tenantId=tenantId,
                        category=str(item.get("category") or ""),
                        recordKind="narrative", objectTerm=kid,
                        content=str(item.get("content") or ""),
                        assertions=[_assertionFor(agentId, item,
                                                  mediumFallback="entry:%s" % kid)],
                        sourceTurnId="entry:%s" % kid,
                        # 源钟随条目投影进治理行（K-09）：条目有就带，没有留空回退入库钟
                        sourceCreatedAt=str(item.get("source_created_at") or "") or None,
                        sourceModifiedAt=str(item.get("source_modified_at") or "") or None,
                        validUntil=str(item.get("valid_until") or "") or None,
                        activityKind="import",
                        activityBasis="EntryLedger.syncFromEntries（条目投影）",
                    ),
                )
                admitted += 1
                # 条目被恢复时，admit 会按内容键折叠回那条 retracted 行——认领它就得让它
                # 重新生效，否则条目活着而治理行是收回状态，投影永远不收敛。
                self._store.reviveRetracted(receipt.factId, reason="条目恢复，重新主张同一说法")
                claims.add(receipt.factId)
                admittedFact = self._store.fact(receipt.factId)
                if admittedFact is not None:
                    activeIndex.add(admittedFact)
                confidences[kid] = admittedFact.get("confidence") if admittedFact else None
                mediums[kid] = self._mediumOf(receipt.factId)

        retracted = self._retractUnclaimed(claims)
        # 校验不在这里补：结论由唯一咽喉 `admit()` 逐笔收口（`closeWrite`），
        # 投影只需把置信度与来源读回去。此处再验一遍就是第二份闭环实现。
        return {"admitted": admitted, "retracted": retracted,
                "confidences": confidences, "mediums": mediums}

    def verifyProjection(self, itemsByAgent: Dict[str, List[Dict[str, Any]]]) -> List[str]:
        """条目在、治理行不在 ⇒ 分叉清单。只报不改——补投的语义还没定（见工单注记）。"""
        drift: List[str] = []
        for agentId, items in itemsByAgent.items():
            activeIndex = _ActiveNarrativeIndex(self._store.activeNarrativeFacts(agentId))
            for item in items:
                kid, key = _identity(item)
                if not kid:
                    drift.append("%s/<无 knowledge_id> 条目缺身份，无法投影" % agentId)
                    continue
                if not key:
                    continue  # 无内容身份本就不进治理层，不算分叉
                tenantId = resolve_tenant(item)
                if activeIndex.find(tenantId, key) is None:
                    drift.append("%s/%s 缺 active 治理行" % (agentId, kid))
        return drift

    # ── 内部 ──────────────────────────────────────────────────

    def _confidenceOf(self, factId: str) -> Optional[float]:
        fact = self._store.fact(factId)
        return fact.get("confidence") if fact else None

    def _mediumOf(self, factId: str) -> str:
        """条目的来源以断言的 medium_ref 为准——那才是审计读得到的东西。

        多条断言时取最近一条：`source` 是条目上的单个展示字段，最近的来源比最早的有用，
        而完整来源史在断言账上，不因这个字段被覆盖而丢失。
        """
        rows = self._store.assertions(factId)
        return str(rows[-1].get("medium_ref", "") or "") if rows else ""

    def _retractUnclaimed(self, claims: Iterable[str]) -> int:
        claimed = set(claims)
        retracted = 0
        for fact in self._store.activeNarrativeFacts():
            if fact["fact_id"] in claimed:
                continue
            self._store.retract(fact["fact_id"], reason="条目已删除或正文被改写")
            retracted += 1
        return retracted
