# -*- coding: utf-8 -*-
"""ContextOrchestrator 折叠、恢复与手动压缩。"""
from __future__ import annotations

import datetime
from typing import Dict, List, Optional

from neurova.context.recovery import assign_turn_ids
from neurova.core.logger import get_logger

logger = get_logger(__name__)

FOLDED_REF_HASH_SAMPLES = 8


def _foldRecallWindowTurnsForShape() -> int:
    """SC-6 读数空形状的 N 值（取 budget_report 具名常量；不可达时回退 8）。

    空形状与真实读数必须同刻度——这里只读常量本身，不另写一份默认值。
    """
    try:
        from neurova.context.budget_report import FOLD_RECALL_WINDOW_TURNS

        return int(FOLD_RECALL_WINDOW_TURNS)
    except Exception:  # noqa: BLE001 - 账本模块不可达时给中性形状
        return 8


class ContextFoldMixin:
    def _advanceFoldGeneration(
        self,
        slot: dict,
        summary: str,
        covers: Optional[List[str]] = None,
        turnIds: Optional[List[str]] = None,
        *,
        session_key: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> None:
        """把本轮新摘要推进代际栈：旧摘要**降一层**保留，而不是被覆盖（T-11a）。

        根因（工单 §12.2 第 1 行）：折叠摘要在改前是**一个字符串**
        （`slot["summary"] = ...`）。每轮折叠原地覆盖上一轮，于是整条被压缩的
        历史永远只塌成一个节点 —— 分辨率梯度（C2）在数据上不可能存在，层即索引
        （C4）也无从落地。

        本方法是代际栈的**唯一写入点**：自动折叠与手动 `/compact` 都经它
        （两处各写一遍必然漂移，那正是本仓反复收口的形态）。栈顶即最新一代。

        **档数不设上限**（工单 §12.1，负责人 2026-09-25 裁定删掉原上限 5）。
        栈深恒等于活代数 —— 每轮折叠是"+1 新代 / 既有代各降一层"的**等量代换**，
        不是只增容器，故删掉上限不会带来无界内存（原先以"不可只增"为由设限的
        偏离记录见台账 §23.1，已随之订正）。§12.5 第 2 条把"只保留最后一层却
        声称轨迹全在"列为假实现，旧上限正是那个形态的轻量版：栈底那一代被丢弃，
        而读数与视图都不能自证丢了什么。
        """
        stack = slot.setdefault("generations", [])
        demoted = []
        for node in stack:
            # 降一层，文本原样（不得就地改写：T-04 的纪律同样适用于摘要层）
            demoted.append({"summary": node["summary"], "level": int(node["level"]) + 1})
        slot["demoted_total"] = int(slot.get("demoted_total") or 0) + len(demoted)

        top = {"summary": summary, "level": self._FOLD_TOP_LEVEL}
        stack = [top] + demoted
        slot["generations"] = stack
        # 栈顶投影：既有读侧（防抖 / 静态桩 / 手动压缩回执）据此逐字不变。
        slot["summary"] = summary
        slot["level"] = top["level"]

        readout = self._contextHealthSlot("fold_layers")
        readout["levels"] = len(stack)
        readout["demoted"] = slot["demoted_total"]
        readout["last_summary_chars"] = len(summary or "")

        # T-11b：把**这一代**写进池并带 covers（层即索引，工单 §12.4）。
        # 三件事必须同批，缺一条索引就是假的：
        #   1) 层序（不可变事实）单调 +1 —— 档号由它派生，不写进归档实体；
        #   2) covers 的 hash 取**本轮新覆盖**那批（`coveredNow`），其数据源就是
        #      折叠缓存 `covered` 集合里刚追加的那一批，不另算一份覆盖事实（§12.3）；
        #   3) 入池走 `archive_summary`（池的唯一写入咽喉）→ 自动继承 T-02 的作用域。
        coveredNow = [h for h in (covers or ()) if h]
        if coveredNow and self.context_pool is not None:
            from neurova.context.fold_index import buildCovers

            slot["fold_seq"] = int(slot.get("fold_seq") or 0) + 1
            archive_args = {}
            if scope is not None:
                archive_args["scope"] = scope
            self.context_pool.archive_summary(
                summary,
                source_summary=slot.get("summary_prev", ""),
                covers=buildCovers(turnIds or (), coveredNow),
                foldSeq=slot["fold_seq"],
                session_id=session_key or self._resolve_window_cache_key(),
                **archive_args,
            )
        slot["summary_prev"] = summary


    def _inlineCoversRef(self, window: list, slot: dict, session_key: Optional[str] = None) -> list:
        """把这一代的 `covers_ref` 追加到窗口里的摘要行尾部（T-11d）。

        引用由 `fold_index.renderCoversRef` 单点派生（与解析同模块，语法只有一个
        出处）；会话身份取 `_resolveWindowCacheKey()`——**与折叠缓存槽同一个键**。
        这一点不是巧合而是必需：引用里的会话 = 索引里的会话 = 缓存槽身份，三处
        同取一条回落链（T-03b）；各取一份就会出现"引用指 A、索引只有 B"的静默落空。

        槽里还没有层序（本轮没推进任何一代，例如摘要失败且无历史摘要）时不追加
        任何东西 —— 编一个引用出来就是伪造寻址能力，比没有引用更坏。
        """
        foldSeq = int(slot.get("fold_seq") or 0)
        if foldSeq <= 0:
            return window
        from neurova.context.fold_index import renderCoversRef

        ref = renderCoversRef(foldSeq, session_key or self._resolve_window_cache_key())
        return [self._withCoversRef(msg, ref) for msg in window]


    @staticmethod
    def _withCoversRef(msg: dict, ref: str) -> dict:
        """给摘要行尾部挂上引用；非摘要行原样返回（幂等：已有引用不重复追加）。"""
        content = str((msg or {}).get("content", ""))
        if msg.get("role") != "system" or "早期对话摘要" not in content:
            return msg
        from neurova.context.fold_index import REF_PREFIX

        if REF_PREFIX in content:
            return msg
        return {**msg, "content": f"{content}\n({ref})"}


    def _assembleResolutionLadder(
        self, window: list, slot: dict, windowBudget: int, session_key: Optional[str] = None
    ) -> list:
        """按位置几何退避装配多档概览行（T-11c，工单 §12.4 第 17 步）。

        **根因**：T-11a/b/d/e 交出的是数据（代际栈、池内层节点、可解析引用、
        后台 rollup），而视图装配器从没改过 —— `compact_window` 产出的那一行摘要
        （= 代际栈顶）被直接拼进 `context` 就结束。实测连跑 6 轮：池内 6 档层节点、
        视图内 1 行摘要。于是 §12.1 的 C2 梯度在数据上不成立，"越远分辨率越低"
        （§12.0 B）无从谈起。

        **为什么替掉那一行、而不是在它后面再补几行**：池索引（`summaryLayers()`）
        是层事实的**唯一读面**（T-11b），它已经含栈顶那一代的原文（`archive_summary`
        存的就是同一个字符串）。留着旧行再加索引行，同一个档会在视图里出现两次。
        索引取不到（从未成功摘要过）时本方法**原样返回** —— 那时视图里那行静态折叠桩
        是诚实的降级面，不能拿"索引里没有"为由把它删掉。

        **额度纪律**：概览区额度 = 窗口预算 − 尾部原文实占（不足地板时取地板）。
        故阶梯总量恒 ≤ 窗口预算，且不留存"额度用多少"这类第二份账本。档数由索引
        深度决定、不设上限（§12.1）；装不下的深档计入 `dropped_levels`，且它们
        仍可由 `covers_ref` 确定性下钻（T-11d）—— 视图省一行不等于内容丢了。
        """
        from neurova.context.fold_index import renderCoversRef
        from neurova.context.fold_resolution import (
            GEO_RATIO,
            MIN_LEVEL_TOKENS,
            fitToBudget,
            ladderBudgets,
            resolutionEnabled,
        )
        from neurova.context.token_estimator import estimate_tokens
        from neurova.context.window_compactor import SUMMARY_PREFIX, estimate_window_tokens

        enabled = resolutionEnabled()
        readout = self._contextHealthSlot("fold_resolution")
        readout.update(
            {
                "enabled": enabled,
                "levels": 1,
                "dropped_levels": 0,
                "budget_ratio": GEO_RATIO,
                "level_budgets": (),
                "truncated_chars": 0,
                "last_error": None,
            }
        )

        summaryRow = next(
            (
                idx
                for idx, msg in enumerate(window or [])
                if (msg or {}).get("role") == "system"
                and SUMMARY_PREFIX in str((msg or {}).get("content", ""))
            ),
            None,
        )
        if summaryRow is None:
            # 本轮没有概览行（未折叠/被更早的分支拦下）：本票无事可做，且不得
            # 凭空造一行出来——没有折叠却声明"概览常驻"就是谎报（§12.5 第 2 条）。
            return window

        pool = getattr(self, "context_pool", None)
        if pool is None or not enabled:
            # 开关关闭（§12.6 回退等式）：视图逐字保留本票之前的形状，读数如实
            # 报 `enabled=False` 且只装栈顶一档 —— 不谎报装配过多档。
            return window

        # **本会话**的档（T-11c 的 A/B 咬出的跨会话泄漏）：层序是会话内的事实，
        # 而台账库按 (user, agent) 分库、内含该 agent 其它会话的层行。不过滤就会
        # 把别人的摘要装进本轮视图（P1-1/T-03 同族）。判据取池的本轮身份
        # （`pool.session_id`，就是写入侧打标的同一个值，不另算一份身份）。
        sessionKey = session_key or self._resolve_window_cache_key()
        layers = list(pool.summaryLayers(session_id=sessionKey))
        if not layers:
            # 本会话从未成功摘要（`fold_seq` 恒 0，或索引里只有别人的档）：
            # 视图里那行是静态折叠桩，是本票之前就有的诚实降级面，原样留着。
            # 此时读数如实报"只有一档"，不拿别人的档充数。
            return window

        tail = [
            msg
            for idx, msg in enumerate(window)
            if idx != summaryRow
        ]
        regionBudget = max(
            MIN_LEVEL_TOKENS, int(windowBudget) - estimate_window_tokens(tail)
        )
        budgets = ladderBudgets(len(layers), regionBudget)

        sessionKey = session_key or self._resolve_window_cache_key()
        rows: list = []
        truncated = 0
        assembled = 0
        # 由远及近（老 → 新）：位置序必须在视图里显式成立，否则"越远分辨率越低"
        # 没有落点（模型读到的是乱序历史）。
        for layer in reversed(layers):
            budget = budgets.get(layer["level"])
            if budget is None:
                continue
            ref = renderCoversRef(layer["fold_seq"], sessionKey)
            refTokens = estimate_tokens(f"\n({ref})")
            body, cut = fitToBudget(
                f"{SUMMARY_PREFIX}{layer['content']}", max(1, budget - refTokens)
            )
            truncated += cut
            rows.append({"role": "system", "content": f"{body}\n({ref})"})
            assembled += 1

        if not assembled:
            return window

        readout["levels"] = assembled
        readout["dropped_levels"] = max(0, len(layers) - assembled)
        readout["level_budgets"] = tuple(
            budgets[layer["level"]] for layer in layers if layer["level"] in budgets
        )
        readout["truncated_chars"] = truncated

        logger.info(
            "[FOLD_RESOLUTION] 视图装配 %d 档概览（索引 %d 档，省 %d 档），"
            "概览区额度 %d，相邻预算比 %d，截断 %d 字符",
            assembled,
            len(layers),
            readout["dropped_levels"],
            regionBudget,
            GEO_RATIO,
            truncated,
        )
        return rows + tail


    def foldRollupWorker(self):
        """折叠 rollup 后台 worker（懒建；开关关闭时返回 None）。

        T-11e：关键路径上的折叠只付**一次**摘要 LLM 调用（判据 6），失败批次的
        重试与补做落到这里。懒建而不是在 `__init__` 里建：装配期没有事件循环，
        `asyncio.ensure_future` 会当场失败（那正是"配置都对却秒挂"的形态）。
        开关关闭时不建 —— 回退等式（§12.6）要求关掉即回到本票之前的形状。
        """
        from neurova.context.fold_rollup import ContextRollupWorker, rollupEnabled

        if not rollupEnabled():
            return None
        worker = getattr(self, "_fold_rollup_worker", None)
        if worker is None:
            worker = ContextRollupWorker(self._commitRollupSummary)
            self._fold_rollup_worker = worker
        return worker


    def _commitRollupSummary(
        self,
        sessionKey: str,
        summary: str,
        covers: List[str],
        turnIds: List[str],
        lastCount: int,
    ) -> None:
        """后台补做**成功**后的写入侧（唯一的提交点）。

        只有摘要成功才走到这里，因此"失败不推进覆盖账"由调用点位置保证 ——
        worker 在失败分支压根不调它（T-05 同族的假账纪律）。

        提交内容与热路径逐字同源：`covered` 集合、`last_count`、代际推进（含写进池
        并带 covers）。`lastCount` 取派发那一刻的窗口条数 —— 后台跑完时窗口早已
        前移，用当前条数会把期间新增的消息一并谎报为已覆盖。
        """
        cache = self._window_compaction_cache.get(sessionKey)
        if cache is None:
            # 会话槽已被近期使用淘汰：不重建槽（重建出来的是一份没有历史的
            # 空账，会把"覆盖了哪些"记错），如实丢弃并让它留痕在 worker 读数里。
            raise RuntimeError(f"SessionSlotEvicted: 折叠缓存槽 {sessionKey} 已淘汰")

        cache["last_count"] = max(int(cache.get("last_count") or 0), int(lastCount))
        for fingerprint in covers:
            cache["covered"].add(fingerprint)
        self._advanceFoldGeneration(
            cache, summary, covers=covers, turnIds=turnIds,
            session_key=sessionKey, scope=cache.get("_turn_scope"),
        )
        # SC-6：后台补做提交的覆盖账同样进折叠后召回率账本（与热路径同源）
        self._noteFoldRecallEvent(sessionKey, covers, cache, reason="rollup")


    def _window_cache_slot(self, key: str) -> dict:
        """取（或建）折叠摘要缓存槽；超上限时淘汰**最久未使用**的槽。

        P1-1/D2：键必须是真身份（旧实现恒 `"_"`，跨会话串台）；槽数必须有上限
        （旧实现的唯一出口是已退役的 `set_session_id` 裁剪）。

        T-03b（工单 §4bis 要求 3）：上限策略是**最近使用**，不是插入序。键数此前
        恒 1（身份取不到），上限无从触发；身份接通后槽数才真增长，故上限策略与
        接线同批落地。口径之差在稳态下可见：被反复引用的老会话若按"建得早"先丢，
        它的摘要会原地重算——等于把"串台"换成"反复失忆"。

        实现靠 dict 的插入序（命中即 pop 后重插，把该键移到队尾），不引第三方
        有序容器，也不另存一份访问时间戳（第二份状态就是第二份漂移源）。
        """
        cache = self._window_compaction_cache
        slot = cache.get(key)
        if slot is not None:
            # 命中即移到队尾：最近使用的那一槽不会被下一次淘汰选中。
            cache.pop(key, None)
            cache[key] = slot
            return slot
        slot = {
            "summary": "",
            "covered": set(),
            "last_count": 0,
            # T-11a：代际栈（最新一代在前）。`summary` / `level` 是栈顶的投影，
            # 保留它们是为了让既有读侧（防抖判定、静态桩沿用、手动压缩回执）
            # 逐字不变 —— 单一事实源是栈，投影只是同一份数据的两个视图。
            "level": 0,
            "generations": [],
        }
        cache[key] = slot
        while len(cache) > self._WINDOW_CACHE_SLOTS:
            cache.pop(next(iter(cache)), None)
        # S6'：新建槽即从会话时间线重放折叠基线（进程重启不丢基线）
        self._restoreFoldBaseline(slot, key)
        return slot


    def _noteFoldRecallEvent(
        self,
        sessionKey: Optional[str],
        covers: list,
        cache: Optional[dict] = None,
        reason: Optional[str] = None,
    ) -> None:
        """SC-6：折叠事件侧记区间指纹（budget_report 单源账本，fail-open）。

        与抽屉命中埋点（semantic_drawer.draw → recordRecallHits）写在**同一本**
        关联账上，聚合面 `foldRecallReadout` 出"折叠后 N 轮召回率"——
        不另造第二套事件账（修复教义第 6 条）。指纹与归档侧同源
        （`_windowChunkHash` = `ContextInput.compute_hash`），两侧才能按 hash 关联。
        `reason` 为触发归因（fold_trigger 封闭原因集；SC-4 基准按因归并用）。
        """
        cleaned = [str(h) for h in (covers or []) if h]
        if not cleaned or not sessionKey:
            return
        try:
            from neurova.context.budget_report import recordFoldIntervals

            recordFoldIntervals(
                str(sessionKey),
                cleaned,
                foldSeq=int((cache or {}).get("fold_seq") or 0) or None,
                reason=reason,
            )
        except Exception:  # noqa: BLE001 - 读数账本故障不阻断折叠主链路
            logger.debug("折叠事件记账失败（忽略）", exc_info=True)


    def _persistFoldBaseline(
        self,
        cache: dict,
        sessionKey: Optional[str],
        coveredNow: list,
        reason: Optional[str] = None,
    ) -> None:
        """折叠基线落会话时间线（append-only；与 CompressionEvent 同一落盘面）。

        covered 取**增量**（本轮新覆盖），重放侧取并集——事件不随会话变长膨胀。
        fail-open：落盘失败不阻断折叠主链路（与 persistCompressionEvent 同纪律）。
        """
        # SC-6：覆盖账推进即记折叠事件（热路径：自动折叠与 /compact 共用本入口）
        self._noteFoldRecallEvent(sessionKey, coveredNow, cache, reason=reason)
        try:
            agent = getattr(self, "_agent", None)
            manager = getattr(agent, "session_manager", None)
            append = getattr(manager, "append_timeline_event", None)
            agentId = getattr(getattr(agent, "config", None), "agent_id", None)
            if not callable(append) or not isinstance(agentId, str) or not agentId:
                return
            if not sessionKey:
                return
            from neurova.context.fold_trigger import FOLD_BASELINE_TIMELINE_KIND

            event = {
                "kind": FOLD_BASELINE_TIMELINE_KIND,
                "ts": datetime.datetime.now().isoformat(),
                "event": {
                    "lastFoldTokens": int(cache.get("last_fold_tokens") or 0),
                    "lastFoldMsgs": int(cache.get("last_fold_msgs") or 0),
                    "lastCount": int(cache.get("last_count") or 0),
                    "foldSeq": int(cache.get("fold_seq") or 0),
                    "summary": str(cache.get("summary") or ""),
                    "covered": [str(h) for h in (coveredNow or []) if h],
                },
            }
            append(str(agentId), str(sessionKey), event)
        except Exception:  # noqa: BLE001 - 基线落盘失败不阻断折叠
            logger.debug("折叠基线落盘失败（忽略）", exc_info=True)


    def _restoreFoldBaseline(self, slot: dict, sessionKey: Optional[str]) -> None:
        """新建折叠槽时从会话时间线重放基线（冷却重建同模式，S6'）。

        重启后 last_fold_tokens/msgs 与 covered 集从时间线恢复，增长门不因
        基线丢失而立即重复折叠；摘要文本随基线恢复（冻结头可重渲染）。
        fail-open：时间线不可读按无基线处理。
        """
        try:
            agent = getattr(self, "_agent", None)
            manager = getattr(agent, "session_manager", None)
            read = getattr(manager, "read_timeline", None)
            agentId = getattr(getattr(agent, "config", None), "agent_id", None)
            if not callable(read) or not isinstance(agentId, str) or not agentId:
                return
            if not sessionKey:
                return
            from neurova.context.fold_trigger import rebuildFoldBaseline

            baseline = rebuildFoldBaseline(read(str(agentId), str(sessionKey)) or [])
            if not baseline:
                return
            if baseline.get("last_fold_tokens"):
                slot["last_fold_tokens"] = int(baseline["last_fold_tokens"])
            if baseline.get("last_fold_msgs"):
                slot["last_fold_msgs"] = int(baseline["last_fold_msgs"])
            if baseline.get("last_count"):
                slot["last_count"] = int(baseline["last_count"])
            if baseline.get("fold_seq"):
                slot["fold_seq"] = int(baseline["fold_seq"])
            covered = baseline.get("covered") or set()
            if covered:
                slot["covered"] = set(covered)
                # SC-6：重放恢复折叠分母（回合未知记 0；重启后的召回尽力计入）
                try:
                    from neurova.context.budget_report import restoreFoldIntervals

                    restoreFoldIntervals(sessionKey, covered)
                except Exception:  # noqa: BLE001 - 读数账本故障不阻断建槽
                    logger.debug("折叠区间重放记账失败（忽略）", exc_info=True)
            summary = str(baseline.get("summary") or "")
            if summary:
                # 摘要随基线恢复为单代栈：冻结头可重渲染，增长门读数连续。
                # 代际阶梯的更深层级仍在池索引（foldSeq 不回退），随后续折叠重建。
                slot["summary"] = summary
                slot["level"] = 1
                slot["generations"] = [{"summary": summary, "level": 1}]
            logger.info(
                "[WINDOW_COMPACT] S6' 折叠基线重放：session=%s last_fold_tokens=%s covered=%d fold_seq=%s",
                sessionKey, slot.get("last_fold_tokens"), len(covered), slot.get("fold_seq"),
            )
        except Exception:  # noqa: BLE001 - 重放失败按无基线处理，不阻断建槽
            logger.debug("折叠基线重放失败（按无基线处理）", exc_info=True)


    def _renderFrozenHead(self, cache: dict, budget_tokens: int, session_key: Optional[str] = None) -> list:
        """B2：把已覆盖前缀渲染成冻结头（代际阶梯，region=整预算）。

        与尾部实占解耦：同一批代际渲染出的行**只取决于（代际栈，预算）**，
        不随本轮尾部大小波动——折叠槽缓存渲染产物（`frozen_head_rows`），
        两次折叠之间逐字节复用。摘要缺失且无代际时返回空（无头可冻结）。
        """
        summary = str(cache.get("summary") or "")
        if not summary and not cache.get("generations"):
            return []
        if summary:
            row = {"role": "system", "content": f"[早期对话摘要] {summary}"}
        else:
            row = {
                "role": "system",
                "content": (
                    "[早期对话摘要] （早期消息已折叠以控制上下文预算；"
                    "如需细节请让我检索历史记忆。）"
                ),
            }
        rows = self._inlineCoversRef([row], cache, session_key=session_key)
        rows = self._assembleResolutionLadder(rows, cache, budget_tokens, session_key=session_key)
        return rows


    def _frozenView(self, msgs: list, cache: dict, session_key: Optional[str] = None) -> list:
        """B2：零折叠轮的视图 = 冻结头 + 未覆盖尾部。

        无已覆盖前缀时原样返回（与改前逐字一致）。冻结头渲染产物缓存在
        折叠槽（`frozen_head_rows`），跨轮逐字节复用。
        """
        from neurova.context.fold_trigger import splitFrozenCoveredPrefix

        frozen, rest = splitFrozenCoveredPrefix(
            msgs, cache.get("covered") or set(), self._windowChunkHash
        )
        if not frozen:
            return msgs
        head_rows = cache.get("frozen_head_rows")
        if not head_rows:
            head_rows = self._renderFrozenHead(
                cache,
                self._effectiveWindowBudget(self._resolve_window_token_budget()),
                session_key=session_key,
            )
        cache["frozen_head_rows"] = head_rows
        return head_rows + rest


    def _recordFoldTriggerReadout(self, decision) -> None:
        """B5：触发判据读数（归因面）——进 context health 的 fold_trigger 槽。"""
        readout = self._contextHealthSlot("fold_trigger")
        readout.update(
            {
                "last_reason": decision.reason,
                "should_fold": bool(decision.should_fold),
                "last_occupancy": round(float(decision.occupancy), 4),
                "last_growth_tokens": int(decision.growth_tokens),
                "last_growth_msgs": int(decision.growth_msgs),
            }
        )
        if decision.should_fold and decision.reason == "growth_gate":
            readout["proactive_folds"] = int(readout.get("proactive_folds") or 0) + 1


    def foldTriggerBaseline(self) -> Dict[str, int]:
        """SC-3：当前会话的折叠基线只读读数（盘点面专用，**不建槽**）。

        返回 `last_fold_tokens` / `last_fold_msgs`——`decideFoldTrigger` 的增量
        基线，与 `_apply_window_budget` 判定点同槽同源；无槽（该会话尚未折叠过）
        时为 0。只读路径不得走 `_window_cache_slot`（那会创建槽并可能挤掉
        其他会话的 LRU 槽位——盘点工具不能有写副作用）。
        """
        try:
            slot = self._window_compaction_cache.get(self._resolve_window_cache_key()) or {}
        except Exception:  # noqa: BLE001 - 身份解析失败按无基线处理（读数不为幻觉）
            slot = {}
        return {
            "last_fold_tokens": int(slot.get("last_fold_tokens") or 0),
            "last_fold_msgs": int(slot.get("last_fold_msgs") or 0),
        }


    async def manual_compact(self, conversation_history: list) -> dict:
        """/compact 手动压缩：无视预算水位强制折叠当前会话窗口。

        与 _apply_window_budget 共用折叠/摘要桥和跨轮缓存——手动压缩
        生成的摘要直接进 _window_compaction_cache，后续轮次超预算折叠
 时携带同一摘要。

        Returns:
            {compacted, folded, kept, tokens_before, tokens_after,
             summary_generated, reason?}
        """
        from neurova.context.window_compactor import (
            compact_window,
            estimate_window_tokens,
            normalizeViewMessages,
        )

        msgs = normalizeViewMessages(conversation_history)
        if not msgs:
            return {"compacted": False, "reason": "empty_history", "folded": 0, "kept": 0,
                    "tokens_before": 0, "tokens_after": 0, "summary_generated": False}

        tokens_before = estimate_window_tokens(msgs)
        # 强制折叠：预算取窗口默认份额的一半（手动压缩意图明确=尽快瘦身）。
        # 与 auto 路径同源（_resolve_window_token_budget → _window_token_budget
        # 覆盖生效），保证测试/运维显式预算下两路结论一致
        budget = max(1500, self._resolve_window_token_budget() // 2)
        manualSessionKey = self._resolve_window_cache_key()
        cache = self._window_cache_slot(manualSessionKey)

        compaction = await compact_window(
            msgs,
            budget,
            summarize=self._build_window_summarizer(),
            previous_summary=cache.get("summary", ""),
        )
        logger.info(
            "[WINDOW_COMPACT] /compact 决策: msgs=%d estimate=%d budget=%d resolved=%d -> compacted=%s",
            len(msgs), tokens_before, budget, self._resolve_window_token_budget(),
            bool(compaction),
        )
        if compaction is None:
            return {"compacted": False, "reason": "under_budget", "folded": 0, "kept": len(msgs),
                    "tokens_before": tokens_before, "tokens_after": tokens_before,
                    "summary_generated": False}

        foldedRef = None
        if compaction.summary:
            # 与自动折叠**共用同一处**分代推进（教义第 6 条：一个契约一处实现）。
            cache["last_count"] = len(msgs)
            from neurova.context_pool import ContextInput, ContextSource

            kept_set = {m["content"] for m in compaction.window}
            coveredNow = []
            turnIdsNow = []
            for m, turnId in assign_turn_ids(msgs):
                if m.get("content", "") in kept_set:
                    continue
                fingerprint = self._windowChunkHash(m)
                cache["covered"].add(fingerprint)
                coveredNow.append(fingerprint)
                turnIdsNow.append(turnId)
            prevFoldSeq = int(cache.get("fold_seq") or 0)
            self._advanceFoldGeneration(
                cache, compaction.summary, covers=coveredNow, turnIds=turnIdsNow,
                session_key=manualSessionKey, scope=cache.get("_turn_scope"),
            )
            # S6'：手动压缩推进的覆盖账/代际同样落时间线（与自动折叠同一事实源）
            self._persistFoldBaseline(
                cache, manualSessionKey, coveredNow, reason="manual_compact"
            )
            if int(cache.get("fold_seq") or 0) > prevFoldSeq:
                # SC-5：仅当这一代真的归档进了池索引（层序推进了），才把寻址
                # 信息透传给回执——没归档就编不出可下钻的引用。
                foldedRef = self._foldedRefReceipt(cache, coveredNow, turnIdsNow)
        elif cache.get("summary"):
            # 无新摘要但旧摘要存在：保留（后续轮次仍携带）
            pass

        logger.info(
            "[WINDOW_COMPACT] /compact 手动压缩: 折叠 %d 条, token %d → %d, LLM摘要=%s",
            compaction.compacted_count, compaction.tokens_before,
            compaction.tokens_after, bool(compaction.summary),
        )
        receipt = {
            "compacted": True,
            "folded": compaction.compacted_count,
            "kept": len(compaction.window),
            "tokens_before": compaction.tokens_before,
            "tokens_after": compaction.tokens_after,
            "summary_generated": bool(compaction.summary),
        }
        if foldedRef is not None:
            receipt["folded_ref"] = foldedRef
        return receipt


    def _foldedRefReceipt(self, slot: dict, coveredNow: list, turnIds: list) -> dict:
        """SC-5：把**刚归档这一代**的寻址信息透传给调用方回执（最小透传，不改折叠行为）。

        引用仍由 `fold_index.renderCoversRef` 单点派生（与视图内联
        `_inlineCoversRef` 同一出处、同一会话身份键 `self._resolve_window_cache_key()`），
        这里只把它带出来，不另造第二份寻址口径。hash 只带具名常量封顶的样本——
        全量在池索引里，可经 `recall_context_span` 下钻取回，不把大段内容塞回执。
        """
        from neurova.context.fold_index import buildCovers, renderCoversRef

        coversFact = buildCovers(turnIds or (), coveredNow or ())
        hashes = [str(h) for h in (coversFact.get("hashes") or [])]
        return {
            "covers_ref": renderCoversRef(
                int(slot.get("fold_seq") or 0), self._resolve_window_cache_key()
            ),
            "turn_range": list(coversFact.get("turn_range") or []),
            "covered_count": len(hashes),
            "hash_samples": hashes[:FOLDED_REF_HASH_SAMPLES],
        }
