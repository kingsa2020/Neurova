# -*- coding: utf-8 -*-
"""ContextOrchestrator 预算公式与工具读数。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ContextBudgetMixin:
    @classmethod
    def _tool_placeholder(cls, msg: dict) -> str:
        """P1-#6（§5.6）：占位串携带硬地址（tool/call/ts），与 executor 溢出
        指针同一寻址语法——模型经 recall_history(session_id, tool_call_id)
        按指针直取，替代"猜子串"。缺 call_id/name 时降级保留可得字段。"""
        name = str((msg or {}).get("name") or (msg or {}).get("tool_name") or "?")
        call = str((msg or {}).get("tool_call_id") or "")
        tail = f" call={call}" if call else ""
        return (
            f"[工具输出已移出上下文: tool={name}{tail}；"
            "完整内容经 recall_history(session_id, tool_call_id) 取回]"
        )


    def _toolPayloadTrigger(self, window_tokens: int, model_window_tokens: Optional[int] = None) -> int:
        """触发线：两条臂取**更松**的那个（任一超标即动手），再抬到收益门槛之上。

        - 绝对臂：载荷合计过 8000 —— 载荷本身就够大，换指针必然划算；
          窗口自适应（对照改进追问批）：模型窗口大时绝对臂随之放大
          （max(8000, 模型窗口×10%)）——大窗口模型容忍更大的工具结果
          原文驻留，小窗口模型维持原线；
        - 相对臂：载荷越过**窗口实占的一半** —— 工具输出已撑满窗口
          （「未触发折叠但工具输出已撑满窗口」那一段由它覆盖）。

        收益门槛是**下限**：载荷太小时换指针省下的还不抵指针自身的 token 开销，
        所以不动手（判据取载荷本身，不看条数——条目再多、总量小也不划算）。
        """
        absolute_arm = self._TOOL_PAYLOAD_TRIGGER_TOKENS
        if model_window_tokens and int(model_window_tokens) > 0:
            absolute_arm = max(
                absolute_arm,
                int(int(model_window_tokens) * self._TOOL_PAYLOAD_WINDOW_SHARE),
            )
        return max(self._TOOL_PAYLOAD_MIN_TOKENS,
                   min(absolute_arm,
                       int(window_tokens * self._TOOL_PAYLOAD_TRIGGER_SHARE)))


    def _recordToolTurnReadout(self, window_msgs: list) -> None:
        """把本视图的工具轮读数写进 `get_context_health()["tool_turns"]`（T-10d）。

        三件事此前**完全不可见**（工单 §11.5 要求的可观测计数）：
        ① 视图内 `assistant.tool_calls` 行数与 `tool` 行数；
        ② 旧数据降级次数 / 重建配对数 / 回退开关使用次数 —— 取自
           `SessionManager.get_model_context_stats()` 的计数器**本体**（重建路径
           才是这些事实的发生地；在这里另记一份就是第二份平行账，两边迟早对不上）；
        ③ `declared_ids` 与实际 `tool_call_id` 不匹配 —— 孤儿 `tool` 行直发 provider
           即 400（配对非法），故计数 + 首次 warning 点名，不静默。

        计数一律取**实际视图**，不重算、不复制。
        """
        from neurova.context.recovery import orphanToolRows

        readout = self._contextHealthSlot("tool_turns")
        readout["turns"] = int(readout.get("turns") or 0) + 1
        readout["rebuilt_tool_rows"] = sum(
            1 for m in window_msgs if (m or {}).get("role") == "tool"
        )
        stats = self._modelContextStats()
        readout["degraded_turns"] = int(stats.get("degraded_turns") or 0)
        readout["rebuilt_pairs"] = int(stats.get("rebuilt_pairs") or 0)
        readout["killswitch_off"] = int(stats.get("killswitch_off") or 0)

        orphaned = orphanToolRows(window_msgs)
        readout["declared_mismatch"] = int(readout.get("declared_mismatch") or 0) + len(orphaned)
        if orphaned:
            ids = [str((m or {}).get("tool_call_id") or "未知") for m in orphaned[:3]]
            readout["last_error"] = (
                "ToolPairingMismatch: 本视图有 %d 条 `role=\"tool\"` 行的 tool_call_id "
                "未被任何 `assistant.tool_calls` 声明（直发 provider 即 400），前几条 id=%s"
                % (len(orphaned), ids)
            )
            logger.warning(
                "工具轮配对不匹配：%d 条孤儿 tool 行（id=%s）—— provider 会以 400 拒绝",
                len(orphaned), ids,
            )


    def _refreshToolRows(self, window_msgs: list) -> None:
        """刷新视图内的 `assistant.tool_calls` 行数与 `tool` 行数（唯一写入处）。"""
        readout = self._contextHealthSlot("tool_turns")
        readout["tool_call_rows"] = sum(
            1 for m in window_msgs
            if (m or {}).get("role") == "assistant" and (m or {}).get("tool_calls")
        )
        readout["tool_rows"] = sum(1 for m in window_msgs if (m or {}).get("role") == "tool")


    def _modelContextStats(self) -> Dict[str, int]:
        """重建路径的计数：读 `SessionManager.get_model_context_stats()` **本体**。

        降级次数、重建配对数、回退开关使用次数都发生在那里（重建方法内部累加），
        在编排器另记一份就是第二份平行账 —— 两边迟早对不上，且对不上时没人能
        说清谁对（教义第 6 条）。读数不可得时按 0 计，不阻断装配。
        """
        manager = getattr(self._agent, "session_manager", None)
        getter = getattr(manager, "get_model_context_stats", None)
        if getter is None:
            return {}
        try:
            stats = getter() or {}
        except Exception:  # noqa: BLE001 - 读数不可得按 0 计，不阻断装配
            return {}
        return {str(k): int(v) for k, v in stats.items() if isinstance(v, (int, float))}


    def _clear_old_tool_results(self, window_msgs: list, model_window_tokens: Optional[int] = None) -> list:
        """microcompact：老工具结果的载荷换成寻址占位指针（原文在池/台账，可直取）。

        触发与保留都按**工具结果载荷**判定（常量注释见类属性处）：载荷越过
        `_toolPayloadTrigger` 即动手；保留最新的、累计载荷不超过载荷一半的原文
        （**至少 1 条**），更早的换成占位指针；极短结果恒保留原文。
        `model_window_tokens`（窗口自适应）：传入模型窗口时，绝对臂随之放大
        （max(8000, 窗口×10%)）——大窗口模型容忍更大的工具结果原文驻留。

        与窗口折叠的分工：折叠管对话文本的**条数**（`keep_min_messages`），本方法
        管工具载荷的**份额**——两根轴各自声明，折叠发生后本方法仍能动手。

        触发事实记进 `get_context_health()["microcompact"]`：下游（视图渲染/下一段
        续写）按它知道本轮有工具原文被换成指针，而不是解析日志猜。
        """
        from neurova.context.window_compactor import WindowTokenMeter

        positions = [
            i for i, m in enumerate(window_msgs) if (m or {}).get("role") == "tool"
        ]
        if not positions:
            return window_msgs

        # 计量单源：与折叠/窗口预算同一把尺（重复计量由 meter 内部缓存承担）
        meter = WindowTokenMeter()
        payload_tokens = meter.total([window_msgs[i] for i in positions])
        trigger_tokens = self._toolPayloadTrigger(
            meter.total(window_msgs), model_window_tokens=model_window_tokens
        )
        readout = self._contextHealthSlot("microcompact")
        readout["calls"] += 1
        # 未触发也记账：载荷与触发线一律写回，"没触发"与"没跑"因此可分、
        # "离触发线还有多远"也不是靠日志猜。
        readout["last_payload_tokens"] = int(payload_tokens)
        readout["last_trigger_tokens"] = int(trigger_tokens)
        if payload_tokens < trigger_tokens:
            readout["last_replaced"] = 0
            readout["last_kept"] = len(positions)
            return window_msgs

        # 保留窗：从最新一条往回累计，直到超出保留预算；**至少保留 1 条**
        keep_budget = payload_tokens * self._TOOL_RESULT_KEEP_SHARE
        keep_from = positions[-1]
        kept_tokens = 0.0
        for i in reversed(positions):
            row_tokens = meter.one(window_msgs[i])
            if kept_tokens and kept_tokens + row_tokens > keep_budget:
                break
            kept_tokens += row_tokens
            keep_from = i

        cleared = list(window_msgs)
        replaced = 0
        for i in positions:
            if i >= keep_from:
                continue
            content = str(cleared[i].get("content", "") or "")
            if len(content) >= self._TOOL_RESULT_MIN_CHARS:
                cleared[i] = {**cleared[i], "content": self._tool_placeholder(cleared[i])}
                replaced += 1

        # B7（对照改进项）：单条巨结果封顶——即便它是保留窗里的最新一条。
        # 一条 30K 的工具结果当轮就把窗口顶高、逼出不必要的整窗折叠；封顶后
        # 占位指针指向池归档原文，模型凭 call=<id> 直取（CCR 同语义）。
        single_capped = 0
        for i in positions:
            row = cleared[i]
            if meter.one(row) <= self._TOOL_RESULT_SINGLE_CEILING:
                continue
            content = str(row.get("content", "") or "")
            if len(content) < self._TOOL_RESULT_MIN_CHARS or content.startswith("[工具输出已移出上下文"):
                continue
            cleared[i] = {**row, "content": self._tool_placeholder(row)}
            single_capped += 1
        if single_capped:
            readout["last_single_capped"] = single_capped

        readout["triggered_calls"] += 1
        readout["last_replaced"] = replaced
        readout["last_kept"] = sum(1 for i in positions if i >= keep_from)
        return cleared


    def _resolveRecallFloor(self) -> int:
        """召回额度地板：窗口预算的既定份额，钳在绝对下限之上。"""
        budget = self._resolve_window_token_budget()
        return min(
            max(self._RECALL_MIN_TOKENS, int(budget * self._RECALL_FLOOR_SHARE)),
            max(self._RECALL_MIN_TOKENS, budget),
        )


    @property
    def _ENVELOPE_MIN_TOKENS(self) -> int:
        """信封额度地板——与召回地板**同一个**判据（改前是两条各写一份的常数）。"""
        return self._resolveRecallFloor()


    def _retrievalBudget(
        self, window_budget: int, window_msgs, blocks: Dict[str, list], user_input
    ) -> int:
        """本轮召回内容额度（**单源**：抽屉与信封共用它的返回值）。

        改前同一份公式在 `build_context` 里写了两遍（抽屉联动处与信封额度处），
        两份各减各的项——口径分裂的典型形态：只要某一处漏减一项，抽屉取回的内容
        就会被信封丢掉，表现形态是"检索产物静默消失"。

        额度 = 窗口预算 − 对话窗口实占 − 信封固定部分 − 本轮用户输入，
        下限为召回地板（窗口已吃满时"剩余"为负，不给地板会把内容压成空串）。
        """
        from neurova.context.token_estimator import estimate_tokens
        from neurova.context.window_compactor import estimate_window_tokens

        return max(
            self._ENVELOPE_MIN_TOKENS,
            window_budget
            - estimate_window_tokens(window_msgs)
            - self._envelopeFixedTokens(blocks)
            - estimate_tokens(str(user_input or "")),
        )


    def _envelopeBudget(
        self, window_budget: int, window_msgs, blocks: Dict[str, list], user_input
    ) -> int:
        """信封额度 = 固定部分 + 召回额度 + 召回行前缀开销（同样是**单源**导出）。

        召回行前缀不可省：抽屉按 `drop.content` 计量，渲染成行还要加
        "[历史回忆] 用户: " 这类前缀；不补进预算则"刚好取满"的内容会被信封丢掉。
        """
        from neurova.context.token_estimator import estimate_tokens

        line_prefix = estimate_tokens(
            "\n".join("[历史回忆] 用户: " for _ in (blocks or {}).get("history", []))
        )
        return (
            self._envelopeFixedTokens(blocks)
            + self._retrievalBudget(window_budget, window_msgs, blocks, user_input)
            + line_prefix
        )


    def _effectiveWindowBudget(self, budget_tokens: int) -> int:
        """过 90% 硬顶后的窗口预算（**单源**：召回额度与窗口裁剪取同一个值）。

        B6-9（P2-6）：改前 `_apply_window_budget` 内部自钳，而召回额度公式用的是
        未钳制的 `window_budget`——同一轮里两处对"窗口预算"理解不一致（配置预算
        大于模型上下文 90% 时，召回按大预算取、窗口按小预算裁）。

        A1（对照改进追问批）：按模型实测的尺子偏差校准——先除因子（ruler 单位
        → 真值单位），后钳 90% 硬顶（硬顶是真值单位）。因子中性 1.0（无采样/
        偏差在带内）时与改前逐字一致。
        """
        try:
            from neurova.core import token_calibration

            modelName = str(getattr(self.config, "llm_model", "") or "")
            calibrationFactor = token_calibration.factorFor(modelName) or 1.0
            if calibrationFactor != 1.0:
                budget_tokens = max(1000, int(budget_tokens / calibrationFactor))
                readout = self._contextHealthSlot("token_calibration")
                readout.update({
                    "model": modelName,
                    "factor": round(float(calibrationFactor), 4),
                    "last_budget_tokens": int(budget_tokens),
                })
        except Exception:  # noqa: BLE001 - 校准失败不阻断预算解析（中性回退）
            pass
        hardLimit = self._resolve_auto_compact_hard_limit()
        if hardLimit and hardLimit < budget_tokens:
            return hardLimit
        return budget_tokens


    def _cacheAdaptiveFoldTarget(self) -> tuple:
        """按缓存画像自适应折叠目标（A4）。

        数据依据（data/usage_history.db 账单真值，2026-11-15 实测）：
        deepseek-v4-flash-vision 命中 38%（前缀缓存真实生效）；而
        qiniu/conatus-free（632 calls）命中 1.2%、nex-n2.6（122 calls）
        命中 0%——两个主力模型**没有有效前缀缓存**。对无缓存模型：视图
        大小直接进账单，折得越深省得越多；对缓存生效模型：维持 0.5
        （浅折保前缀，命中红利更大）。

        证据门槛：该模型样本 ≥20 calls 才判定（流量太小判不了）；
        NEUROVA_CACHE_ADAPTIVE_FOLD=0 关闭。返回 (目标 ratio, 画像)。
        """
        import os as _os

        model = str(getattr(self.config, "llm_model", "") or "")
        profile: Dict[str, Any] = {
            "model": model, "calls": 0, "hit_rate": 0.0, "sufficient": False,
        }
        target = self._FOLD_TARGET_DEFAULT
        try:
            if _os.environ.get("NEUROVA_CACHE_ADAPTIVE_FOLD", "1") != "0":
                from neurova.core.usage_history import get_usage_history

                profile = get_usage_history().cache_profile_for_model(
                    model, min_calls=self._CACHE_PROFILE_MIN_CALLS
                )
                if (
                    profile["sufficient"]
                    and profile["hit_rate"] < self._CACHE_PROFILE_HIT_FLOOR
                ):
                    target = self._FOLD_TARGET_NO_CACHE
        except Exception:  # noqa: BLE001 - 画像不可达时维持默认目标
            pass
        return target, profile


    def _poolEconomicsAllows(self, envelope: str, env_budget: int, window_budget: int) -> bool:
        """池分支的经济性判据闸（与非池分支**同一份判据、同一份读数**）。

        与非池分支的差别只在"代价/收益"的取数来源：这里拟折叠对象是**信封本体**
        （`env_budget` 已是它该落到的额度），不涉及历史淘汰。

        默认关 ⇒ 恒放行（池上现网行为零变更），读数照样落 `_poolDiscardReadout`。
        """
        from neurova.context.compression_economics import evaluateCompressionEconomics
        from neurova.context.token_estimator import estimate_tokens, isRulerCalibrated

        foldable = estimate_tokens(envelope)
        verdict = evaluateCompressionEconomics(
            foldable_tokens=foldable,
            summary_tokens=env_budget,
            occupied_tokens=window_budget,
            window_ceiling=self._resolve_auto_compact_hard_limit() or 0,
            prior_compression_ratio=getattr(self, "_poolCompressionRatio", None),
            ruler_calibrated=isRulerCalibrated(),
        )
        self._poolEconomicsReadout = {
            "enabled": self._poolEconomicsEnabled(),
            "action": verdict.action.value,
            "profit": verdict.profit,
            "cost": verdict.cost,
            "prior_ratio": getattr(self, "_poolCompressionRatio", None),
            "deferred_reason": None if verdict.act else verdict.action.value,
        }
        if not self._poolEconomicsEnabled():
            return True
        return verdict.act


    def _poolEconomicsEnabled(self) -> bool:
        """池分支开关：与注入器分支同一个治理键（单源，不新开开关）。"""
        try:
            from neurova.security.governance_settings import resolve_flag

            return resolve_flag(
                "compression_economics_enabled", "NEUROVA_COMPRESSION_ECONOMICS"
            )
        except Exception as e:  # noqa: BLE001 - 治理面不可读按默认关处置（安全侧）
            logger.debug("池分支压缩经济性开关解析失败，按默认关处置: %s", e)
            return False


    def _resolve_window_token_budget(self) -> int:
        """窗口 token 预算：显式覆盖（_window_token_budget，测试/运维用）优先，
        否则模型元数据预算（get_token_budget_for_model）。

        组合口径（显式化 2026-09-14）：池预算（模型窗口×0.6 视图安全系数，
        钳 [4000,400000]）× 窗口份额 0.6 = 模型窗口约 36%，下限钳 3000。
        默认不再设固定 100000 上限——预算随模型窗口自适应（8k→3000 /
        32k→11520 / 128k→47185 / 200k→72000 / 1M→240000）；需要成本上限时
        用 NEUROVA_WINDOW_BUDGET_CAP 显式指定。

        窗口只是 prompt 的一部分（system 前缀/工具 schema/记忆注入共享）。
        """
        override = getattr(self, "_window_token_budget", None)
        if override:
            return max(1000, int(override))
        try:
            from neurova.context_pool import ContextPool

            model_name = str(getattr(self.config, "llm_model", "") or "gpt-4")
            provider_id = str(getattr(self.config, "llm_provider", "") or "")
            pool_budget = ContextPool.get_token_budget_for_model(
                model_name, provider_id=provider_id
            )
        except Exception:  # noqa: BLE001 - 预算查询失败不阻断
            pool_budget = 16000
        # 自适应上界：仅当环境变量显式给出正整数时才限制，否则按模型窗口份额走。
        import os as _os

        raw_cap = str(_os.environ.get("NEUROVA_WINDOW_BUDGET_CAP", "") or "").strip()
        cap: Optional[int] = None
        if raw_cap:
            try:
                parsed = int(raw_cap)
                if parsed > 0:
                    cap = parsed
            except (TypeError, ValueError):
                cap = None
        budget = int(pool_budget * self._WINDOW_SHARE_OF_POOL_BUDGET)
        if cap is not None:
            budget = min(budget, max(3000, cap))
        return max(3000, budget)


    @staticmethod
    def _envelopeFixedTokens(blocks: Dict[str, list]) -> int:
        """信封**固定部分**的 token 占用：外壳（免疫句）+ `<time>` + 非召回块。

        抽屉与信封的额度计算共用它——这是"单源额度"的可证伪形态：若某处
        自己再算一份，两处口径就会漂移（外壳/时间块被漏算），额度分配随之失衡，
        表现形态正是"召回取回来了、信封却把它丢掉"。
        """
        from neurova.context.envelope import build_envelope, build_time_block

        fixed = {
            tag: "\n".join(str(x) for x in lines)
            for tag, lines in (blocks or {}).items()
            if tag != "history" and lines
        }
        fixed["time"] = build_time_block()
        from neurova.context.token_estimator import estimate_tokens

        return estimate_tokens(build_envelope(fixed))


    def _compute_window_budget(
        self,
        system_instructions: list,
        developer_instructions: list,
        tools_desc: str,
    ) -> int:
        """预算再扣减：本轮固开头部（system 前缀/工具描述/记忆注入位）占多少，
        窗口份额同步收窄，防止「窗口按满额预算装配后总 prompt 仍超」。
        """
        from neurova.context.token_estimator import estimate_tokens

        try:
            # tools_desc 已含于 developer_instructions（build_context 装配处
            # append），不重复加算——双计会把窗口预算压得过小
            overhead = 0
            for instruction in list(system_instructions or []) + list(developer_instructions or []):
                overhead += estimate_tokens(str(instruction))
            return max(1000, self._resolve_window_token_budget() - overhead)
        except Exception:  # noqa: BLE001
            return self._resolve_window_token_budget()


    def _build_window_summarizer(self):
        """摘要桥（懒构建）：池已有 summarizer 时复用其 LLM 通道。"""
        if self._window_summarizer is not None:
            return self._window_summarizer

        async def _summarize(dropped_msgs, previous_summary=""):
            pool = self.context_pool
            summarizer = getattr(pool, "_summarizer", None) if pool else None
            if summarizer is None:
                return None
            from neurova.context_pool import ContextInput, ContextSource

            chunks = [
                ContextInput(
                    source=ContextSource.CONVERSATION,
                    content=(m or {}).get("content", ""),
                    metadata={"role": (m or {}).get("role", "user")},
                )
                for m in dropped_msgs or []
            ]
            return await summarizer.summarize(chunks, previous_summary=previous_summary)

        self._window_summarizer = _summarize
        return self._window_summarizer


    def _resolve_auto_compact_hard_limit(self) -> Optional[int]:
        """自动压缩硬顶：min 候选 = 模型上下文窗口×90%。

        显式覆盖（_window_hard_limit，测试/运维用）优先；否则经 llm_router
        统一入口取模型元数据窗口；不可得返回 None（退回既有窗口预算语义）。
        """
        override = getattr(self, "_window_hard_limit", None)
        if override:
            return max(1000, int(override))
        try:
            from neurova.llm.llm_router import resolveModelContextWindowDetail

            model_name = str(getattr(self.config, "llm_model", "") or "")
            provider_id = str(getattr(self.config, "llm_provider", "") or "")
            window, _source = resolveModelContextWindowDetail(model_name, provider_id)
            if window and window > 0:
                return max(1000, int(window * 0.9))
        except Exception:  # noqa: BLE001 - 硬顶解析失败退回原语义
            pass
        return None
