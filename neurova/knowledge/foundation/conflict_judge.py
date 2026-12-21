"""冲突判定器（工单 007，设计文档 §5 段4、G03/G04）。

分歧是一等对象而不是静默覆盖：分类、定严重度、给策略、**并留下可读的依据**。
没有依据就不自动裁决——自动错一次的代价比留一条待审高。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Mapping, Optional

from neurova.core.logger import get_logger
from neurova.knowledge.feedback_prior import (
    AUTHORITY_CONFLICT_MARGIN,
    authoritySignal,
)

from .admission import NARRATIVE_RECORD_KIND
from .source_profile import SourceProfile, inferTrustBySource, selectSourcePolicy

logger = get_logger(__name__)

CONFLICT_KINDS: tuple = ("value", "qualifier", "type", "temporal", "cardinality")

#: D-27 时效窄修开关（AH-11）：on=未来/过期事实不参与当前值裁决；off=旧行为。
ENV_TEMPORAL_CONFLICT_WINDOW = "NEUROVA_ONTOLOGY_TEMPORAL_CONFLICT_WINDOW"


def temporalConflictWindowMode() -> str:
    """D-27 现值形读数：on|off，unset/非法回落 on（缺陷根修默认开）。"""
    raw = str(os.environ.get(ENV_TEMPORAL_CONFLICT_WINDOW) or "").strip().lower()
    return raw if raw in ("on", "off") else "on"
RESOLUTION_POLICIES: tuple = (
    "most_recent", "highest_confidence", "credibility_weighted", "keep_both", "manual",
)

_BASE_SEVERITY: Dict[str, float] = {
    "value": 0.60, "qualifier": 0.50, "type": 0.55, "temporal": 0.35, "cardinality": 0.55,
}


class KnowledgeConflictJudge:
    """在同一 (主体, 谓词) 上聚合新旧事实，判三值中的 `contradicts` 分支。"""

    def __init__(self, store: Any, termRegistry: Any = None) -> None:
        self._store = store
        self._registry = termRegistry

    # ── 分类 ──────────────────────────────────────────────────

    def detect(self, subjectLabel: str, predicateTermId: str,
               tenantId: str = "default",
               effectiveOnly: bool = False) -> List[Dict[str, Any]]:
        """在同一 (主体, 谓词) 上找分歧；叙述记录（条目正文）另按条目划范围。

        分歧的前提是"两条说法在说同一件事"。三元组里"同一件事"就是消解后的主体；
        条目正文不是——`documented_as` 基数天然不限，三条都叫 `note` 的条目是三份文档，
        不是同一说法的三个值。把它们当 value 冲突裁决，等于拿"最新的那份"把活着条目
        的治理行判成 superseded：真数据实测 130 条里 5 行被这样裁决掉、10 条条目永远
        查不到 active 行，装载即报投影分叉且不收敛（admit 按内容键折回的还是那条非活动行）。
        同一条目改了正文仍走这里——新说法取代旧说法，账上留痕（019b-2 判据）。
        """
        groups: Dict[Any, List[Dict[str, Any]]] = {}
        candidates = self._store.candidateFactsForConflict(
            subjectLabel, predicateTermId, tenantId)
        if effectiveOnly:
            effective = set(self._store.effectiveFactIds(
                [str(f["fact_id"]) for f in candidates], tenantId=tenantId))
            candidates = [f for f in candidates if str(f["fact_id"]) in effective]
        for fact in candidates:
            if _derivedBy(fact):
                # 推导结论不是"同一 slot 的竞争主张"，而是同一条规则对同一主体给出的
                # 多条后件实例。让它们互相取代，传递闭包会自己裁掉自己：甲→丁 顶掉
                # 甲→丙，而甲→丁 的依据恰恰是甲→丙。生退归推导账本管（022），不归裁决管。
                continue
            groups.setdefault((_qualifierKey(fact), _entryScopeOf(fact)), []).append(fact)

        conflicts: List[Dict[str, Any]] = []
        for members in groups.values():
            distinct = {str(m.get("object_term", "")) for m in members}
            if len(distinct) < 2:
                continue
            kind = self._classify(
                members, qualifierScoped=_qualifierKey(members[0]) != "{}",
                tenantId=tenantId)
            conflicts.append({
                "kind": kind,
                "subject_key": members[0]["subject_key"],
                "predicate_term_id": predicateTermId,
                "member_fact_ids": [m["fact_id"] for m in members],
                "severity": self._severity(kind, members),
                "cross_agent": len({m.get("agent_id") for m in members}) > 1,
            })
        return sorted(conflicts, key=lambda c: (-c["severity"], c["member_fact_ids"][0]))

    def _classify(self, members: List[Dict[str, Any]], qualifierScoped: bool,
                  tenantId: str = "default") -> str:
        if any(_hasClosedWindow(m) for m in members) and self._windowsDisjoint(members):
            return "temporal"
        if self._registry is not None:
            cardinality = self._registry.maxCardinality(
                members[0]["predicate_term_id"], tenantId=tenantId)
            if cardinality == 1 and len(members) > 1:
                return "cardinality"
        return "qualifier" if qualifierScoped else "value"

    @staticmethod
    def _windowsDisjoint(members: List[Dict[str, Any]]) -> bool:
        ordered = sorted(members, key=lambda m: (str(m.get("valid_until") or ""), m["fact_id"]))
        for earlier in ordered:
            if not earlier.get("valid_until"):
                continue
            for later in ordered:
                if later is earlier:
                    continue
                boundary = str(later.get("valid_from") or later.get("recorded_at") or "")
                if boundary and str(earlier["valid_until"]) <= boundary:
                    return True
        return False

    @staticmethod
    def _severity(kind: str, members: List[Dict[str, Any]]) -> float:
        score = _BASE_SEVERITY.get(kind, 0.5)
        if all(m.get("evidence_state") == "evidenced" for m in members):
            score += 0.20
        if len({m.get("agent_id") for m in members}) > 1:
            score += 0.10
        return round(min(score, 1.0), 4)

    # ── 策略与依据 ────────────────────────────────────────────

    def decide(self, members: List[Dict[str, Any]],
               tenantId: str = "default", *,
               conflictKind: str = "",
               profiles: Optional[Mapping[str, SourceProfile]] = None) -> Dict[str, Any]:
        """返回 (policy, basis, winner)。basis 为空即不得自动裁决。

        阶梯顺序刻意如此：confidence 自 009 起是断言聚合出来的**派生值**，
        再拿它排在原始支持数之前就是循环论证，故排在 credibility_weighted 之后。
        """
        # W8 冲突策略数据化（specs/2026-11-12 §9）：谓词行声明了 conflict_policy
        # （v48 列）时按声明直接裁决——四策略闭集，声明缺省走既有阶梯（零漂移）。
        declared = ""
        if self._registry is not None and members:
            term = None
            try:
                term = self._registry.term(
                    members[0].get("predicate_term_id") or "", tenantId=tenantId)
            except Exception:  # noqa: BLE001 - 注册表故障回退阶梯
                term = None
            declared = str((term or {}).get("conflict_policy") or "").strip()
        blind = [m for m in members if m.get("evidence_state") != "evidenced"]
        if blind:
            names = ", ".join(
                "%s(evidence_state=%s)" % (m["fact_id"], m.get("evidence_state")) for m in blind
            )
            return {"policy": "manual", "winner": None,
                    "basis": "成员无据可依，不得按通过处理: %s" % names}

        # K-09 源钟（台账 §6-570 裁定 2026-11-07）：排序键＝逐行 COALESCE
        # (source_modified_at, recorded_at)——源文档更新的一方赢，回填旧文档不再
        # 被"今天才入库"冒充成最新；无源时间的行回退入库钟（存量行为零漂移）。
        # valid_from 是业务生效窗，只归 temporal 分类管，不进这个排序。
        def _recencyClock(member: Dict[str, Any]) -> tuple:
            source = str(member.get("source_modified_at") or "")
            if source:
                return source, "source_modified_at"
            return str(member.get("recorded_at") or ""), "recorded_at"

        if declared == "manual":
            return {"policy": "manual", "winner": None,
                    "basis": "谓词声明 manual（W8 conflict_policy 数据化）"}
        if declared == "keep_both":
            return {"policy": "keep_both", "winner": None,
                    "basis": "谓词声明 keep_both（多值关系保留双行，不自动取代）"}
        # rowid 进排序键只为同刻并列时稳定取"后写入者"（rowid 单调递增），
        # 不参与下面的可分性阶梯——断言支持数/置信仍可胜过新近（K-09 语义不松）。
        ordered = sorted(members, key=lambda m: (_recencyClock(m)[0],
                                                 int(m.get("_rowid") or 0), m["fact_id"]))
        if declared == "most_recent":
            winner = ordered[-1]
            return {"policy": "most_recent", "winner": winner["fact_id"],
                    "basis": "谓词声明 most_recent（W8 conflict_policy 数据化）"}
        if declared == "credibility_weighted":
            best = max(members, key=lambda m: float(m.get("credibility") or 0.0))
            return {"policy": "credibility_weighted", "winner": best["fact_id"],
                    "basis": "谓词声明 credibility_weighted（W8 conflict_policy 数据化）"}
        if declared == "highest_confidence":
            best = max(members, key=lambda m: float(m.get("confidence") or 0.0))
            return {"policy": "highest_confidence", "winner": best["fact_id"],
                    "basis": "谓词声明 highest_confidence（W8 conflict_policy 数据化）"}
        if profiles:
            sourceVerdict = selectSourcePolicy(
                [str(member.get("fact_id") or "") for member in members],
                profiles,
                conflictKind=conflictKind,
            )
            if sourceVerdict is not None:
                return sourceVerdict
        if len({_recencyClock(m)[0] for m in ordered}) > 1:
            winner = ordered[-1]
            winnerClockName = _recencyClock(winner)[1]
            clocks = ", ".join(
                "%s(%s=%s)" % (m["fact_id"], _recencyClock(m)[1], _recencyClock(m)[0])
                for m in ordered
            )
            return {"policy": "most_recent", "winner": winner["fact_id"],
                    "basis": "按源钟裁决：%s（%s=%s）晚于其余成员 [%s]"
                             % (winner["fact_id"], winnerClockName,
                                _recencyClock(winner)[0], clocks)}

        supports = {int(m.get("assertion_count") or 0) for m in members}
        if len(supports) > 1:
            winner = max(members, key=lambda m: (int(m.get("assertion_count") or 0), m["fact_id"]))
            detail = ", ".join("%s=%s" % (m["fact_id"], m.get("assertion_count")) for m in members)
            return {"policy": "credibility_weighted", "winner": winner["fact_id"],
                    "basis": "断言支持数分胜负（assertion_count %s）" % detail}

        confidences = {m.get("confidence") for m in members}
        if None not in confidences and len(confidences) > 1:
            winner = max(members, key=lambda m: (float(m["confidence"]), m["fact_id"]))
            return {"policy": "highest_confidence", "winner": winner["fact_id"],
                    "basis": "按置信裁决：%s（confidence=%s）高于其余成员"
                             % (winner["fact_id"], winner.get("confidence"))}

        # 同刻写入（Windows 时钟 ~15ms 精度下常见）且支持/置信全并列时：
        # 叙述行（同一条目的先后说法）按写入序定先后——rowid 大者后写，胜出
        # （019b-2：条目改正文必须留下被取代的旧说法，不能悬着不裁）；
        # 三元组是同一 slot 的竞争主张，置信并列仍留人工，不静默挑选。
        # rowid 全同（手工成员字典）同样退回 manual。
        rowids = {int(m.get("_rowid") or 0) for m in members}
        narrative = all(m.get("record_kind") == NARRATIVE_RECORD_KIND for m in members)
        if narrative and len(rowids) > 1:
            winner = ordered[-1]
            return {"policy": "most_recent", "winner": winner["fact_id"],
                    "basis": "同刻并列按写入序裁决：%s 后写入（rowid=%s）晚于 %s"
                             % (winner["fact_id"], winner.get("_rowid"),
                                ", ".join("%s(rowid=%s)" % (m["fact_id"], m.get("_rowid"))
                                          for m in ordered[:-1]))}

        # UO-6：权威度信号（evidence/confidence/source_profile/采纳三态组合）作为
        # 最后一级裁决信号——前面已过证据门（全员 evidenced 才走到这里）；差不足
        # 阈值仍留人工，不把细微信号冒充确定依据。
        signals = {}
        for member in members:
            factId = str(member.get("fact_id") or "")
            profile = profiles.get(factId) if profiles else None
            trust = float(profile.trust) if profile is not None else None
            signals[factId] = authoritySignal(member, sourceTrust=trust)
        if len(members) >= 2:
            rankedAuthority = sorted(
                members,
                key=lambda m: (signals[str(m.get("fact_id") or "")]["prior"],
                               str(m.get("fact_id") or "")),
                reverse=True,
            )
            topId = str(rankedAuthority[0].get("fact_id") or "")
            runnerId = str(rankedAuthority[1].get("fact_id") or "")
            topSignal = signals[topId]
            runnerSignal = signals[runnerId]
            margin = float(topSignal["prior"]) - float(runnerSignal["prior"])
            if margin >= AUTHORITY_CONFLICT_MARGIN:
                return {
                    "policy": "credibility_weighted",
                    "winner": topId,
                    "basis": "按权威度信号裁决：%s 权威度 %.2f 高于 %s %.2f（%s）"
                             % (topId, topSignal["prior"], runnerId,
                                runnerSignal["prior"],
                                "；".join(topSignal["reasons"])),
                }

        return {"policy": "manual", "winner": None,
                "basis": "新近、置信、断言支持与权威度信号均无区分依据"}

    def _auditSkip(self, subjectLabel: str, predicateTermId: str, tenantId: str,
                   reason: str, memberIds: List[str],
                   auditSink: Optional[List[str]]) -> None:
        """AH-11：跳过成账的诚实审计（指标落 core/metrics 由 S4b 接线）。"""
        try:
            from neurova.core.metrics import get_metrics

            get_metrics().record_conflict_skipped(reason)
        except Exception as exc:  # noqa: BLE001 - 指标故障不影响裁决
            logger.debug("冲突跳过指标记录失败: %s", exc)
        try:
            activityId = self._store.insertActivity(
                kind="conflict_skipped",
                inputs={"subject_label": subjectLabel, "predicate": predicateTermId,
                        "reason": reason, "member_fact_ids": list(memberIds)},
                basis="ah11-d27-window", toolVersion="conflict-judge",
                tenantId=tenantId,
            )
        except Exception as exc:  # noqa: BLE001 - 审计失败不影响裁决
            logger.debug("冲突裁决审计写入失败: %s", exc)
            return
        if auditSink is not None:
            auditSink.append(activityId)

    def _profilesFromMembers(
        self,
        members: List[Dict[str, Any]],
        tenantId: str = "default",
    ) -> Optional[Mapping[str, SourceProfile]]:
        """从 qualifier 恢复源画像；缺 trust 时按同源采纳历史自动估，样本不足不裁。"""
        profiles: Dict[str, SourceProfile] = {}
        inferred = None
        for member in members:
            raw = (member.get("qualifier") or {}).get("_source_profile")
            if not isinstance(raw, dict):
                return None
            sourceType = str(raw.get("sourceType") or "")
            if not sourceType:
                return None
            trustValue = raw.get("trust")
            if trustValue is None:
                if inferred is None:
                    inferred = inferTrustBySource(
                        self._store,
                        agentId=str(member.get("agent_id") or "default"),
                        tenantId=tenantId,
                    )
                stats = inferred.get(sourceType)
                if stats is None:
                    return None
                trust = float(stats["trust"])
            else:
                try:
                    trust = float(trustValue)
                except (TypeError, ValueError) as exc:
                    logger.debug("源画像 trust 非法，无法恢复该成员画像: %r (%s)", trustValue, exc)
                    return None
            profiles[str(member.get("fact_id") or "")] = SourceProfile(
                sourceType=sourceType,
                trust=trust,
                latency=float(raw.get("latency") or 0.0),
                granularity=str(raw.get("granularity") or ""),
            )
        return profiles or None

    def record(self, subjectLabel: str, predicateTermId: str,
               tenantId: str = "default", *, now: Any = None,
               decision: Optional[str] = None,
               profiles: Optional[Mapping[str, SourceProfile]] = None,
               auditSink: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """检测并成账；可自动裁决的顺手取代败方。重复检测同一组成员不再开新账。

        AH-11（D-27）：on 档只以当前有效事实为裁决成员（未来/过期不参与；
        过滤后成员<2 或无真实值差异则跳过成账）。`decision="deferred"` 时
        整组跳过（状态机未来计划由调用方处理）。`auditSink` 收跳过审计 id。
        """
        recorded: List[Dict[str, Any]] = []
        detected = self.detect(subjectLabel, predicateTermId, tenantId)
        if not detected:
            return recorded
        windowOn = temporalConflictWindowMode() == "on"
        from .knowledge_facts import _now as _factNow
        nowValue = now if now is not None else _factNow()
        with self._store.batchScope():
            for conflict in detected:
                memberIds = list(conflict["member_fact_ids"])
                if decision == "deferred":
                    continue
                if windowOn:
                    memberIds = self._store.effectiveFactIds(
                        memberIds, now=nowValue, tenantId=tenantId)
                    if len(memberIds) < 2:
                        self._auditSkip(subjectLabel, predicateTermId, tenantId,
                                        "member_lt_2", conflict["member_fact_ids"],
                                        auditSink)
                        continue
                    members = self._store.factsByIds(memberIds)
                    if len({str(m.get("object_term") or "") for m in members}) < 2:
                        self._auditSkip(subjectLabel, predicateTermId, tenantId,
                                        "no_value_distinct",
                                        conflict["member_fact_ids"], auditSink)
                        continue
                members = self._store.factsByIds(memberIds)
                effectiveProfiles = (
                    profiles
                    if profiles is not None
                    else self._profilesFromMembers(members, tenantId=tenantId)
                )
                verdict = self.decide(
                    members, tenantId=tenantId,
                    conflictKind=str(conflict.get("kind") or ""),
                    profiles=effectiveProfiles,
                )
                status = "auto_resolved" if verdict["winner"] else "pending"
                conflictId = self._store.insertConflict(
                    kind=conflict["kind"],
                    subjectKey=conflict["subject_key"],
                    predicateTermId=conflict["predicate_term_id"],
                    memberFactIds=memberIds,
                    severity=conflict["severity"],
                    recommendedPolicy=verdict["policy"],
                    policyBasis=verdict["basis"],
                    status=status,
                    winnerFactId=verdict["winner"],
                    tenantId=tenantId,
                )
                if conflictId is None:
                    continue
                if verdict["winner"]:
                    self._applySupersede(memberIds, verdict["winner"])
                self._markMutuallyContradicted(memberIds)
                conflict.update({
                    "conflict_id": conflictId, "status": status,
                    "recommended_policy": verdict["policy"], "policy_basis": verdict["basis"],
                })
                recorded.append(conflict)
        return recorded

    def _markMutuallyContradicted(self, memberFactIds: List[str]) -> None:
        """冲突双方互写 contradicted_by——只记账不回写，读侧就看不见矛盾。"""
        for factId in memberFactIds:
            self._store.markContradicted(factId, [m for m in memberFactIds if m != factId])

    def _applySupersede(self, memberFactIds: List[str], winnerId: str) -> None:
        for loser in memberFactIds:
            if loser == winnerId:
                continue
            row = self._store.fact(loser)
            if row and row.get("status") == "active":
                self._store.supersede(winnerId, loser, reason="conflict auto_resolved")


def _derivedBy(fact: Dict[str, Any]) -> str:
    """这条行是推导来的还是被主张的——推导结论不参与取值裁决（见 detect）。"""
    return str((fact.get("qualifier") or {}).get("derived_by") or "")


def _qualifierKey(fact: Dict[str, Any]) -> str:
    # shared_from 是租户投影的血缘注记（§8-P2），不是业务限定条件——
    # 参与分组会把"同一 slot 的竞争主张"按来源拆散，冲突就此漏判。
    qualifier = dict(fact.get("qualifier") or {})
    qualifier.pop("shared_from", None)
    # 源画像只是裁决注记，不是业务限定条件——参与分组会把同 slot 冲突按来源拆散。
    qualifier.pop("_source_profile", None)
    return json.dumps(qualifier, ensure_ascii=False, sort_keys=True)


def _entryScopeOf(fact: Dict[str, Any]) -> str:
    """叙述行的分歧范围＝它所属的那一条条目；三元组恒为同一标记，分组行为与从前逐字相同。

    条目 id 只有一个落点 `source_turn_id`，前缀却有两种（回填 `legacy:`、账本 `entry:`），
    同一条目不能因前缀不同就各判各的——所以取前缀后的 id。溯源为空的叙述行没有归属，
    退回自己的客体自锁成一组：它不与任何行打架，也不会被顶掉。
    """
    if fact.get("record_kind") != NARRATIVE_RECORD_KIND:
        return "n/a"
    turn = str(fact.get("source_turn_id", "") or "")
    for prefix in ("entry:", "legacy:"):
        if turn.startswith(prefix):
            return turn[len(prefix):]
    return turn or str(fact.get("object_term", ""))


def _hasClosedWindow(fact: Dict[str, Any]) -> bool:
    return bool(fact.get("valid_until"))
