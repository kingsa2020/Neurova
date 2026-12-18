"""事实库使用记账：token 用量、注入/采纳归因与读面（usage ledger）。

自 `knowledge_facts.py` 迁出（尺寸棘轮：3024 行 > 3000 硬上限）。本模块只依
赖连接/锁与主类提供的 `_requireFact`，不反向 import 主模块——`KnowledgeFactStore`
以 mixin 继承，方法在实例上仍是同一份行为，调用方零迁移。
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Tuple

from neurova.core.time_utils import nowIso as _now


class UsageLedgerMixin:
    """写入即记账：事实/条目两级 token 归因与注入、采纳、三态读面。

    行只增不改：同一事实被多轮注入各记一行，读面按窗口聚合；
    「估计值」与「实测值」分列，不用估算冒充计费口径。
    """

    def recordTokenUsage(
        self,
        factIds: List[str],
        promptTokens: int = 0,
        completionTokens: int = 0,
        sourceTurnId: str = "",
        turnId: str = "",
        phase: str = "generation",
        model: str = "",
        estimated: bool = False,
    ) -> int:
        """按命中事实均分一次回答的 token。

        轮级幂等优先用 `turnId`（同会话第二轮不会因 source_turn_id 相同被跳过）；
        没有 turnId 的旧调用仍按 sourceTurnId 幂等。均分是明确估计
        （attribution='even_split'），不冒充逐条真实成本。
        """
        ids = list(dict.fromkeys(str(f) for f in (factIds or []) if f))
        prompt = max(0, int(promptTokens or 0))
        completion = max(0, int(completionTokens or 0))
        if not ids or (prompt == 0 and completion == 0):
            return 0
        with self._lock, self._conn:
            if turnId:
                for factId in ids:
                    exists = self._conn.execute(
                        "SELECT 1 FROM knowledge_fact_usage"
                        " WHERE turn_id = ? AND fact_id = ? AND phase = ? LIMIT 1",
                        (str(turnId), factId, str(phase)),
                    ).fetchone()
                    if exists:
                        return 0
            elif sourceTurnId:
                exists = self._conn.execute(
                    "SELECT 1 FROM knowledge_fact_usage"
                    " WHERE source_turn_id = ? AND phase = ? LIMIT 1",
                    (str(sourceTurnId), str(phase)),
                ).fetchone()
                if exists:
                    return 0
            valid: List[str] = []
            for factId in ids:
                try:
                    self._requireFact(factId)
                    valid.append(factId)
                except LookupError:
                    continue
            if not valid:
                return 0
            n = len(valid)
            pBase, pRem = divmod(prompt, n)
            cBase, cRem = divmod(completion, n)
            stamp = _now()
            for index, factId in enumerate(valid):
                p = pBase + (1 if index < pRem else 0)
                c = cBase + (1 if index < cRem else 0)
                self._conn.execute(
                    "INSERT INTO knowledge_fact_usage (usage_id, fact_id, source_turn_id,"
                    " prompt_tokens, completion_tokens, total_tokens, attribution, recorded_at,"
                    " turn_id, phase, model, estimated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("kus_%s" % uuid.uuid4().hex[:12], factId, str(sourceTurnId),
                     p, c, p + c, "even_split", stamp,
                     str(turnId), str(phase), str(model), int(bool(estimated))),
                )
            if turnId and phase == "generation":
                self._recordTurnUsage(
                    turnId, sourceTurnId, model, prompt, completion,
                    prompt + completion, 0, "even_split",
                )
        return len(valid)

    def _recordTurnUsage(
        self, turnId: str, sessionId: str, model: str,
        prompt: int, completion: int, attributed: int,
        unattributed: int, attribution: str,
        retrievalUnattributed: int = 0,
    ) -> None:
        if not turnId:
            return
        self._conn.execute(
            "INSERT INTO knowledge_turn_usage"
            " (turn_id, session_id, model, prompt_tokens, completion_tokens,"
            " attributed_tokens, unattributed_tokens, attribution,"
            " retrieval_unattributed_tokens, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(turn_id) DO UPDATE SET"
            " session_id = excluded.session_id, model = excluded.model,"
            " prompt_tokens = excluded.prompt_tokens,"
            " completion_tokens = excluded.completion_tokens,"
            " attributed_tokens = excluded.attributed_tokens,"
            " unattributed_tokens = excluded.unattributed_tokens,"
            " attribution = excluded.attribution",
            (str(turnId), str(sessionId), str(model), int(prompt), int(completion),
             int(attributed), int(unattributed), str(attribution),
             max(0, int(retrievalUnattributed)), _now()),
        )

    def recordRetrievalUnattributed(
        self,
        turnId: str,
        tokens: int,
        *,
        sessionId: str = "",
        model: str = "",
    ) -> int:
        """记检索侧未归因 token（无生成行时也立行）；返回写入的 token 数。"""
        count = max(0, int(tokens or 0))
        if not turnId or count <= 0:
            return 0
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO knowledge_turn_usage"
                " (turn_id, session_id, model, recorded_at, retrieval_unattributed_tokens)"
                " VALUES (?,?,?,?,?)",
                (str(turnId), str(sessionId), str(model), _now(), count),
            )
            self._conn.execute(
                "UPDATE knowledge_turn_usage SET retrieval_unattributed_tokens = ?,"
                " session_id = CASE WHEN session_id = '' THEN ? ELSE session_id END,"
                " model = CASE WHEN model = '' THEN ? ELSE model END"
                " WHERE turn_id = ?",
                (count, str(sessionId), str(model), str(turnId)),
            )
        return count

    def recordEntryTokenUsage(
        self,
        entryIds: List[str],
        promptTokens: int = 0,
        completionTokens: int = 0,
        sourceTurnId: str = "",
        turnId: str = "",
        phase: str = "generation",
        model: str = "",
        estimated: bool = False,
    ) -> int:
        """文档条目的均分 token 账；与 fact 表分表，轮级幂等键相同。"""
        ids = list(dict.fromkeys(str(e) for e in (entryIds or []) if e))
        prompt = max(0, int(promptTokens or 0))
        completion = max(0, int(completionTokens or 0))
        if not ids or (prompt == 0 and completion == 0):
            return 0
        with self._lock, self._conn:
            if turnId:
                for entryId in ids:
                    exists = self._conn.execute(
                        "SELECT 1 FROM knowledge_entry_usage"
                        " WHERE turn_id = ? AND entry_id = ? AND phase = ? LIMIT 1",
                        (str(turnId), entryId, str(phase)),
                    ).fetchone()
                    if exists:
                        return 0
            n = len(ids)
            pBase, pRem = divmod(prompt, n)
            cBase, cRem = divmod(completion, n)
            stamp = _now()
            for index, entryId in enumerate(ids):
                p = pBase + (1 if index < pRem else 0)
                c = cBase + (1 if index < cRem else 0)
                self._conn.execute(
                    "INSERT INTO knowledge_entry_usage (usage_id, entry_id, source_turn_id,"
                    " turn_id, phase, prompt_tokens, completion_tokens, total_tokens,"
                    " attribution, model, estimated, recorded_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("kes_%s" % uuid.uuid4().hex[:12], entryId, str(sourceTurnId),
                     str(turnId), str(phase), p, c, p + c, "even_split",
                     str(model), int(bool(estimated)), stamp),
                )
        return len(ids)

    def _recordEntryTurnAttribution(
        self, turnId: str, sessionId: str, model: str, attributed: int,
        promptTokens: int = 0, completionTokens: int = 0,
    ) -> None:
        prompt = max(0, int(promptTokens or 0))
        completion = max(0, int(completionTokens or 0))
        entryAttributed = max(0, int(attributed))
        total = prompt + completion
        # 独立 entry 写账（无 fact 行）也必须在轮总量上留下真实 prompt/completion，
        # 不能落成 0/0 而 entry_attributed_tokens>0（F-04）；已有 fact 行时 IGNORE 保留原值。
        self._conn.execute(
            "INSERT OR IGNORE INTO knowledge_turn_usage"
            " (turn_id, session_id, model, prompt_tokens, completion_tokens,"
            " attributed_tokens, unattributed_tokens, attribution,"
            " entry_attributed_tokens, recorded_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (str(turnId), str(sessionId), str(model), prompt, completion,
             0, max(0, total - entryAttributed), "even_split",
             entryAttributed, _now()),
        )
        self._conn.execute(
            "UPDATE knowledge_turn_usage SET entry_attributed_tokens = ?"
            " WHERE turn_id = ?",
            (entryAttributed, str(turnId)),
        )

    def recordEntryTokenUsageAllocations(
        self,
        turnId: str,
        allocations: Dict[str, Tuple[int, int]],
        *,
        promptTokens: int,
        completionTokens: int,
        sourceTurnId: str = "",
        model: str = "",
        estimated: bool = False,
        attribution: str = "even_split",
    ) -> int:
        """文档条目的生成 token 分摊；差额由调用方的轮总量统一收口。"""
        if not turnId:
            return 0
        prompt = max(0, int(promptTokens or 0))
        completion = max(0, int(completionTokens or 0))
        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT 1 FROM knowledge_entry_usage"
                " WHERE turn_id = ? AND phase = 'generation' LIMIT 1",
                (str(turnId),),
            ).fetchone()
            if exists:
                return 0
            valid: Dict[str, Tuple[int, int]] = {
                str(entryId): (max(0, int(p or 0)), max(0, int(c or 0)))
                for entryId, (p, c) in (allocations or {}).items()
                if str(entryId)
            }
            attributed = sum(p + c for p, c in valid.values())
            total = prompt + completion
            if attributed > total:
                raise ValueError(
                    "entry token 分摊超出本轮总量: allocated=%d > total=%d"
                    % (attributed, total)
                )
            stamp = _now()
            for entryId, (p, c) in valid.items():
                self._conn.execute(
                    "INSERT INTO knowledge_entry_usage (usage_id, entry_id, source_turn_id,"
                    " turn_id, phase, prompt_tokens, completion_tokens, total_tokens,"
                    " attribution, model, estimated, recorded_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("kes_%s" % uuid.uuid4().hex[:12], entryId, str(sourceTurnId),
                     str(turnId), "generation", p, c, p + c, str(attribution),
                     str(model), int(bool(estimated)), stamp),
                )
            if attributed:
                self._recordEntryTurnAttribution(
                    turnId, sourceTurnId, model, attributed, prompt, completion
                )
        return len(valid)

    def recordTokenUsageAllocations(
        self,
        turnId: str,
        allocations: Dict[str, Tuple[int, int]],
        *,
        promptTokens: int,
        completionTokens: int,
        sourceTurnId: str = "",
        model: str = "",
        estimated: bool = False,
        attribution: str = "even_split",
        additionalAttributed: int = 0,
    ) -> int:
        """按给定 fact→(prompt, completion) 分摊写账；差额进 unattributed。

        与 recordTokenUsage 的均分路径互斥：同一 (turn_id, phase=generation)
        已有行即幂等返回；不把未归因部分硬塞给某条事实。
        """
        if not turnId:
            return 0
        prompt = max(0, int(promptTokens or 0))
        completion = max(0, int(completionTokens or 0))
        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT 1 FROM knowledge_turn_usage WHERE turn_id = ? LIMIT 1",
                (str(turnId),),
            ).fetchone()
            if exists:
                return 0
            valid: Dict[str, Tuple[int, int]] = {}
            for factId, (p, c) in (allocations or {}).items():
                try:
                    self._requireFact(str(factId))
                except LookupError:
                    continue
                valid[str(factId)] = (max(0, int(p or 0)), max(0, int(c or 0)))
            attributed = sum(p + c for p, c in valid.values())
            total = prompt + completion
            extra = max(0, int(additionalAttributed or 0))
            if attributed + extra > total:
                raise ValueError(
                    "fact token 分摊超出本轮总量: allocated=%d+%d > total=%d"
                    % (attributed, extra, total)
                )
            stamp = _now()
            for factId, (p, c) in valid.items():
                self._conn.execute(
                    "INSERT INTO knowledge_fact_usage (usage_id, fact_id, source_turn_id,"
                    " prompt_tokens, completion_tokens, total_tokens, attribution, recorded_at,"
                    " turn_id, phase, model, estimated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("kus_%s" % uuid.uuid4().hex[:12], factId, str(sourceTurnId),
                     p, c, p + c, str(attribution), stamp,
                     str(turnId), "generation", str(model), int(bool(estimated))),
                )
            self._recordTurnUsage(
                turnId, sourceTurnId, model, prompt, completion,
                attributed,
                max(0, total - attributed - extra),
                attribution,
            )
        return len(valid)

    def tokenUsageMetrics(self, limit: int = 20) -> Dict[str, Any]:
        """按事实聚合的归因 token；均分口径随读数一起返回。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS events,"
                " COUNT(DISTINCT COALESCE(NULLIF(turn_id, ''), source_turn_id)) AS turns,"
                " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                " COALESCE(SUM(total_tokens), 0) AS total_tokens"
                " FROM knowledge_fact_usage"
            ).fetchone()
            top = self._conn.execute(
                "SELECT fact_id, SUM(total_tokens) AS total_tokens, COUNT(*) AS events"
                " FROM knowledge_fact_usage GROUP BY fact_id"
                " ORDER BY total_tokens DESC, fact_id LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            phases = self._conn.execute(
                "SELECT phase, SUM(total_tokens) AS total_tokens, COUNT(*) AS events"
                " FROM knowledge_fact_usage GROUP BY phase ORDER BY phase"
            ).fetchall()
            attrs = self._conn.execute(
                "SELECT attribution, COUNT(*) AS events, SUM(total_tokens) AS total_tokens"
                " FROM knowledge_fact_usage GROUP BY attribution ORDER BY attribution"
            ).fetchall()
            turn = self._conn.execute(
                "SELECT COUNT(*) AS turns,"
                " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                " COALESCE(SUM(attributed_tokens), 0) AS attributed_tokens,"
                " COALESCE(SUM(unattributed_tokens), 0) AS unattributed_tokens,"
                " COALESCE(SUM(entry_attributed_tokens), 0) AS entry_attributed_tokens,"
                " COALESCE(SUM(retrieval_unattributed_tokens), 0)"
                " AS retrieval_unattributed_tokens"
                " FROM knowledge_turn_usage"
            ).fetchone()
            retrieval_attributed = int(self._conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM knowledge_fact_usage"
                " WHERE phase = 'retrieval'"
            ).fetchone()["total"] or 0)
            entry_retrieval_attributed = int(self._conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0) AS total FROM knowledge_entry_usage"
                " WHERE phase = 'retrieval'"
            ).fetchone()["total"] or 0)
            entry_row = self._conn.execute(
                "SELECT COUNT(*) AS events,"
                " COUNT(DISTINCT COALESCE(NULLIF(turn_id, ''), source_turn_id)) AS turns,"
                " COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,"
                " COALESCE(SUM(completion_tokens), 0) AS completion_tokens,"
                " COALESCE(SUM(total_tokens), 0) AS total_tokens"
                " FROM knowledge_entry_usage"
            ).fetchone()
            entry_phases = self._conn.execute(
                "SELECT phase, SUM(total_tokens) AS total_tokens, COUNT(*) AS events"
                " FROM knowledge_entry_usage GROUP BY phase ORDER BY phase"
            ).fetchall()
            entry_top = self._conn.execute(
                "SELECT entry_id, SUM(total_tokens) AS total_tokens, COUNT(*) AS events"
                " FROM knowledge_entry_usage GROUP BY entry_id"
                " ORDER BY total_tokens DESC, entry_id LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            estimated = self._conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN estimated = 1 THEN total_tokens ELSE 0 END), 0)"
                " AS estimated_tokens, COALESCE(SUM(total_tokens), 0) AS total_tokens"
                " FROM knowledge_fact_usage"
            ).fetchone()
        attributions = [r["attribution"] for r in attrs]
        turn_total = int(turn["prompt_tokens"] or 0) + int(turn["completion_tokens"] or 0)
        fact_total = int(estimated["total_tokens"] or 0)
        return {
            "events": int(row["events"] or 0),
            "turns": int(row["turns"] or 0),
            "prompt_tokens": int(row["prompt_tokens"] or 0),
            "completion_tokens": int(row["completion_tokens"] or 0),
            "attributed_total_tokens": int(row["total_tokens"] or 0),
            "attribution": (
                attributions[0] if len(attributions) == 1
                else ("mixed" if attributions else None)
            ),
            "by_fact": [dict(r) for r in top],
            "by_phase": [dict(r) for r in phases],
            "attribution_breakdown": [dict(r) for r in attrs],
            "turn_totals": {
                "turns": int(turn["turns"] or 0),
                "prompt_tokens": int(turn["prompt_tokens"] or 0),
                "completion_tokens": int(turn["completion_tokens"] or 0),
                "attributed_tokens": int(turn["attributed_tokens"] or 0),
                "unattributed_tokens": int(turn["unattributed_tokens"] or 0),
                "entry_attributed_tokens": int(turn["entry_attributed_tokens"] or 0),
                "unattributed_share": (
                    round(int(turn["unattributed_tokens"] or 0) / turn_total, 6)
                    if turn_total else None
                ),
                "retrieval_unattributed_tokens": int(
                    turn["retrieval_unattributed_tokens"] or 0
                ),
                "retrieval_unattributed_share": (
                    round(
                        int(turn["retrieval_unattributed_tokens"] or 0)
                        / (retrieval_attributed + entry_retrieval_attributed
                           + int(turn["retrieval_unattributed_tokens"] or 0)),
                        6,
                    )
                    if (retrieval_attributed + entry_retrieval_attributed
                        + int(turn["retrieval_unattributed_tokens"] or 0))
                    else None
                ),
            },
            "entry_usage": {
                "events": int(entry_row["events"] or 0),
                "turns": int(entry_row["turns"] or 0),
                "prompt_tokens": int(entry_row["prompt_tokens"] or 0),
                "completion_tokens": int(entry_row["completion_tokens"] or 0),
                "total_tokens": int(entry_row["total_tokens"] or 0),
                "by_entry": [dict(r) for r in entry_top],
                "by_phase": [dict(r) for r in entry_phases],
            },
            "estimated_token_share": (
                round(int(estimated["estimated_tokens"] or 0) / fact_total, 6)
                if fact_total else None
            ),
        }
