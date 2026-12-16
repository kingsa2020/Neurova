# -*- coding: utf-8 -*-
"""ContextOrchestrator 反思注入、归档与窗口指纹。"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.context.recovery import assign_turn_ids
from neurova.core.logger import get_logger

logger = get_logger(__name__)


def dedupe_experience_sources(experiences, crystallized_patterns):
    """D1 经验注入收敛：普通经验与结晶产物按内容键去重（结晶优先保留）。

    此前两条注入管线（EKB 经验 / PatternCrystallizer 产物）互不感知，
    同一条经验会以 70/80 两个优先级重复进池。key = 内容去空白前 100 字符。

    工单 007：普通经验的优先级改由 006 的采纳后证据决定，不再无条件 70——
    "上次照这条做砸了"与"上次照这条做成了"不得在 prompt 里同权争位。
    证据缺席（NULL / 其他生产者给的裸条目）回落基线 70：没测到既不是加分项
    也不是扣分项（D1）。结晶产物的 80 基准不动，其生命周期归 017。

    工单 015：人工降权接进同一张表，压在全部证据档之下（`demoted 45`）。
    `endorsed` **不占档**——人说过"可以用"不等于这条被执行成功过，让它冒领 78
    就是把判断洗成证据；`suppressed` 也不在这里处理，隐藏已在检索侧出局。
    Returns: List[(tag, content, priority)]
    """
    import re as _re

    _ADOPTION_PRIORITY = {
        "success": 78,
        "unevidenced": 65,
        "failure": 55,
    }
    _EXPERIENCE_BASELINE = 70
    _DEMOTED_PRIORITY = 45

    def _key(c: str) -> str:
        return _re.sub(r"[\s]+", "", str(c))[:100]

    def _prio(item) -> int:
        if isinstance(item, dict) and item.get("operator_disposition") == "demoted":
            return _DEMOTED_PRIORITY
        outcome = item.get("adoption_outcome") if isinstance(item, dict) else None
        return _ADOPTION_PRIORITY.get(outcome, _EXPERIENCE_BASELINE)

    seen = set()
    out = []
    # 结晶产物先入（同内容时按优先级保留结晶副本）
    pairs = [(("[结晶经验] ", p, 80)) for p in (crystallized_patterns or [])] + [
        (("", e, _prio(e))) for e in (experiences or [])
    ]
    for tag, item, prio in pairs:
        content = item.get("content", str(item)) if isinstance(item, dict) else str(item)
        k = _key(content)
        if k in seen:
            continue
        seen.add(k)
        out.append((tag, content, prio))
    return out


def reflectionLessonText(entry: Any) -> str:
    """反思条目的注入正文——选择侧与渲染侧共用的唯一取法（`insights[0]` 优先）。

    P3 选择、B6-11 进视图文本比对与 envelope 渲染都必须读同一段文字，否则
    "选中的"与"注入的"会各说一套（教义第 6 条）。
    """
    insights = getattr(entry, "insights", None) or []
    return str((insights[0] if insights else getattr(entry, "content", "")) or getattr(entry, "title", ""))


def _relevanceFiltered(entries: list, user_input: str) -> list:
    """按当前输入做**软相关过滤**：至少一条有重叠才剔除无关条目，全零重叠退回全集。

    旧实现不看当前输入，旧教训会被无条件取回。这里只做过滤、不改排序；
    分词复用知识库批次的单源实现（`_tokenize_for_match`），不引入新分词器。
    """
    query = str(user_input or "").strip()
    if not query or not entries:
        return entries
    try:
        from neurova.skills.experience_knowledge_base import _tokenize_for_match
    except Exception:  # noqa: BLE001 - 分词缺席时保持旧行为，不阻断注入
        return entries
    queryTokens = set(_tokenize_for_match(query))
    if not queryTokens:
        return entries
    scored = [
        (len(queryTokens & set(_tokenize_for_match(reflectionLessonText(entry)))), entry)
        for entry in entries
    ]
    if not any(score for score, _ in scored):
        return entries
    return [entry for score, entry in scored if score > 0]


def select_reflection_logs(
    growth_log_manager,
    total_limit: int = 3,
    validated_limit: int = 2,
    user_input: str = "",
) -> list:
    """P3 注入分层（效力闭环 2026-09-15；2026-12-15 补相关性）：

    - 资格：VALIDATED / APPLIED / PENDING（rejected/archived 排除——负反馈
      与过期治理在此收口，脱离恒定注入但仍可被池语义召回）；
    - 相关性：`user_input` 非空时先做软过滤（全零重叠退回全集），避免旧教训
      与当前任务无关也占名额；缺省空串保持旧行为；
    - 排序：已验证按置信 top2 优先；不足名额用待应用/待验证（最新优先）补足；
    - 总量 ≤3 条，取代旧 validated(3)+pending(2) 的 5 条恒定噪声。
    """
    if not growth_log_manager:
        return []
    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionLogStatus

    entries = growth_log_manager.read_logs(limit=50)
    eligible = [
        e
        for e in entries
        if e.status
        in (
            ReflectionLogStatus.VALIDATED,
            ReflectionLogStatus.PENDING,
            ReflectionLogStatus.APPLIED,
        )
    ]
    eligible = _relevanceFiltered(eligible, user_input)
    validated = sorted(
        [e for e in eligible if e.status == ReflectionLogStatus.VALIDATED],
        key=lambda e: e.confidence,
        reverse=True,
    )[:validated_limit]
    others = [
        e for e in eligible if e.status in (ReflectionLogStatus.PENDING, ReflectionLogStatus.APPLIED)
    ]  # read_logs 已按时间倒序
    selected = list(validated)
    selected.extend(others[: max(0, total_limit - len(selected))])
    return selected


async def mark_injected_logs(growth_log_manager, logs: list) -> None:
    """P0a 注入即生效：pending→applied（幂等，已 applied 不重写），
    本轮注入 id 痕迹挂 turn ContextVar 供落盘/效力裁决。"""
    from neurova.cognitive_layers.meta_cognition_layer.growth_log import ReflectionLogStatus
    from neurova.core.turn_context import set_turn_injected_reflections

    for entry in logs:
        if entry.status == ReflectionLogStatus.PENDING:
            await growth_log_manager.mark_as_applied(entry.id)
    set_turn_injected_reflections([e.id for e in logs])


class ContextReflectionMixin:
    async def _finishContext(
        self,
        context: List[Dict[str, Any]],
        *,
        reflectionCandidates: Optional[list] = None,
        authoredTexts: Optional[list] = None,
    ) -> List[Dict[str, Any]]:
        """装配出口的唯一收尾点（D5 / B6-11）：反思记账 + 降档兜底。

        **为什么收在出口而不是各装配分支里**：三条分支（池 / 非池降级 / 非池
        经 builder）各自 `return`，账目必须按**真发出去的视图**判——按分支各写
        一份判定就是三份判据，改一处漏两处（修复教义第 6 条）。且分支内部
        `draw` 之后还有一步 `compress_envelope` 确定性淘汰，只有出口能看见
        最终落地形态。

        A12-01：本轮反思候选/作者文本由 build_context 以参数传入（并发会话
        各自隔离），不再读共享 self._turnReflectionCandidates。
        """
        try:
            await self._accountReflectionInjection(
                context,
                candidates=reflectionCandidates,
                authored=authoredTexts,
            )
        except Exception as exc:  # noqa: BLE001 - 记账故障不阻断上下文构建
            readout = self._contextHealthSlot("reflection_injection")
            readout["last_error"] = f"{type(exc).__name__}: {exc}"
            logger.warning("反思进视图记账失败（已在读数点名）: %s", exc)
        # P1-6：注入 write-ahead——装配出口先落账、后进模型。三条分支的最终
        # 视图都从这里出去（本方法是唯一出口），取最后一条 user 消息（信封 +
        # 本轮输入）字节级留痕：崩在「模型已见、回复未落盘」之间时，账本是
        # 知道模型当时看到了什么的唯一事实源。会话身份缺席（非聊天路径）不记
        # ——没有会话就没有可挂的账本。落账失败不阻断（读数与日志点名）。
        try:
            from neurova.core.turn_context import get_turn_session_id
            from neurova.context.injection_ledger import recordInjection

            _waSession = get_turn_session_id()
            if _waSession:
                _lastUser = next(
                    (m for m in reversed(context)
                     if isinstance(m, dict) and m.get("role") == "user"),
                    None,
                )
                if _lastUser is not None:
                    recordInjection(
                        _waSession,
                        kind="final_user_view",
                        content=str(_lastUser.get("content") or ""),
                        meta={"messages_in_view": len(context)},
                    )
        except Exception as exc:  # noqa: BLE001 - 账本故障不阻断上下文构建
            logger.warning("注入 write-ahead 落账失败（不阻断）: %s", exc)
        return context


    async def _accountReflectionInjection(
        self,
        context: List[Dict[str, Any]],
        *,
        candidates: Optional[list] = None,
        authored: Optional[list] = None,
    ) -> None:
        """进视图才记账 + 未进视图降档兜底（D5 两条，单点实现）。

        - **记账**：`applied` 与本轮痕迹（`core.turn_context` 的
          `injected_reflections`，效力裁决的输入）只给真的出现在视图注入面里的
          条目 —— 判据是 `context/reflection_view.enteredViewIds`（客观文本比对，
          按 `parse_envelope` 解析信封块），不是"draw 取出了它"，也不是"选中了它"。
        - **降档**：连续 `VIEW_MISS_LIMIT` 轮被选中却从未进视图的条目走**既有**
          降档单一事实源 `GrowthLogManager.register_negative_feedback`（只降不删，
          跌破阈值转 rejected）。不新建降档实现：第二份置信度账必然漂移。
        """
        from neurova.context.reflection_view import VIEW_MISS_LIMIT, enteredViewIds

        if candidates is None:
            candidates = list(getattr(self, "_turnReflectionCandidates", None) or [])
            self._turnReflectionCandidates = []
        else:
            candidates = list(candidates)
        if authored is None:
            authored = list(getattr(self, "_turnAuthoredTexts", None) or [])
            self._turnAuthoredTexts = []
        else:
            authored = list(authored)
        readout = self._contextHealthSlot("reflection_injection")
        readout["selected"] = len(candidates)
        readout["missed"] = 0
        readout["entered_view"] = 0
        readout["last_error"] = None
        if not candidates:
            return

        lessons = [(entry.id, self._reflectionLesson(entry)) for entry in candidates]
        entered = enteredViewIds(context, lessons, authored)
        enteredCandidates = [entry for entry in candidates if entry.id in entered]
        missedCandidates = [entry for entry in candidates if entry.id not in entered]

        readout["entered_view"] = len(enteredCandidates)
        readout["missed"] = len(missedCandidates)

        # 复用既有的"标记并挂痕迹"单源（`mark_injected_logs`）——它只负责已被
        # 确认进视图的那批，判定在 `enteredViewIds` 一处。**空集也要写**：痕迹的
        # 语义是"本轮真进视图的反思 id"，不写就沿用上一轮的值，效力裁决会拿旧痕迹
        # 去裁决一个从没注入过教训的轮次（实测：本轮 history 块被压缩整块淘汰后，
        # 痕迹仍留着上一轮的 id）。
        await mark_injected_logs(self.growth_log_manager, enteredCandidates)
        # 降档：连击按条目累计，进视图即清零
        streaks = self._reflectionMissStreaks()
        for entry in enteredCandidates:
            streaks.pop(entry.id, None)
        for entry in missedCandidates:
            streak = streaks.get(entry.id, 0) + 1
            if streak >= VIEW_MISS_LIMIT:
                streaks[entry.id] = 0
                if self.growth_log_manager is not None:
                    self.growth_log_manager.register_negative_feedback(entry.id)
                    readout["demoted"] += 1
            else:
                streaks[entry.id] = streak


    def _reflectionMissStreaks(self) -> dict:
        """逐条目的「连续未进视图」计数表（实例级惰性补建，见类级声明处）。"""
        streaks = getattr(self, "_reflectionMissStreak", None)
        if not isinstance(streaks, dict):
            streaks = self._reflectionMissStreak = {}
        return streaks


    @staticmethod
    def _reflectionLesson(entry: Any) -> str:
        """条目的教训正文（渲染侧同一个取法：`insights[0]` 优先，回落 content/title）。"""
        return reflectionLessonText(entry)


    @staticmethod
    def _windowChunkIdentity(message: Dict[str, Any]) -> tuple:
        """窗口消息 →（归档来源域, 内容）的**唯一**派生处。

        归档侧按来源分域：`role=tool` 走 `TOOL_CALL`，其余走 `CONVERSATION`。
        折叠侧的指纹与防召回集合必须复用同一份派生——各自写一份"一律
        CONVERSATION"会让工具结果这一支永远匹配不到池内条目（B6-10 批次 B：
        零丢失判据报假缺失，而防召回对工具归档恒不命中，折叠白做）。
        """
        from neurova.context_pool import ContextSource

        msg = message or {}
        if msg.get("role") == "tool":
            return ContextSource.TOOL_CALL, msg.get("content", "")
        return ContextSource.CONVERSATION, msg.get("content", "")


    def _windowChunkHash(self, message: Dict[str, Any]) -> str:
        """窗口消息的归档指纹（与归档侧同源，见 `_windowChunkIdentity`）。"""
        from neurova.context_pool import ContextInput

        source, content = self._windowChunkIdentity(message)
        return ContextInput.compute_hash(source, content)


    def _archive_conversation_to_pool(self, conversation_context: List[Dict[str, Any]], *, session_id=None, scope=None) -> None:
        """P1-1① 写入侧归档：对话轮次打标 + tool 结果以 TOOL_CALL 源入池。

        - user 消息开新轮（assign_turn_ids → turn_N）
        - role=tool 的消息以 TOOL_CALL 源归档并写 pairs_with=当前轮——
          配对完整性校验（pool.draw 出口 validate_pairing）的锚点；
          视图选取产生的孤儿会在出口被剔除，池内归档不受影响
        - A12-01：`session_id` / `scope` 显式透传给 add_context（并发会话隔离）。
        """
        # 局部导入（与 build_context 同模式，避免模块级循环依赖）
        from neurova.context_pool import ContextInput, ContextSource

        archived_hashes: set = set()
        # QwenPaw 对照批 C4：tool_call_id → 工具名反查表（recall 防自污染的打标依据）
        tool_name_by_call_id: Dict[str, str] = {}
        for msg, _tid in assign_turn_ids(conversation_context):
            for call in (msg or {}).get("tool_calls") or []:
                call_id = (call or {}).get("id")
                call_name = ((call or {}).get("function") or {}).get("name") or ""
                if call_id and call_name:
                    tool_name_by_call_id[str(call_id)] = str(call_name)
        for msg, turn_id in assign_turn_ids(conversation_context):
            role = (msg or {}).get("role", "user")
            source, content = self._windowChunkIdentity(msg)
            archived_hashes.add(ContextInput.compute_hash(source, content))
            if source == ContextSource.TOOL_CALL:
                tool_call_id = msg.get("tool_call_id")
                metadata = {
                    "role": "tool",
                    "turn_id": turn_id,
                    "pairs_with": turn_id,
                    "tool_call_id": tool_call_id,
                    # C4：工具名随条目落池——recall 族工具的结果在召回读侧被排除
                    # （防"上次 recall 的结果"污染本次检索）。
                    "tool_name": tool_name_by_call_id.get(str(tool_call_id))
                    or msg.get("name") or "",
                }
            else:
                metadata = {"role": role, "turn_id": turn_id}
            self.context_pool.add_context(
                ContextInput(source=source, content=content, metadata=metadata),
                session_id=session_id,
                scope=scope,
            )
        # 修2：暴露本轮归档的窗口 hash 集（窗口折叠发生在归档之后——零丢失判据）
        self._last_archived_window_hashes = archived_hashes


    @staticmethod
    def _buildRecentTurnsAnchor(window_msgs) -> str:
        """B10 解法（双通道之近轮通道）：近轮要点锚。

        从最近 3 条视图消息提取要点（各截 160 字符）。短输入（"继续"）的
        任务语境经此进入近轮通道——高门槛（0.75）、小预算（召回额度×30%）、
        带 [近轮相关] 标注，不再混入输入通道（单复合锚的泄漏根因）。
        """
        tail = [
            str((m or {}).get("content") or "").strip()
            for m in (window_msgs or [])[-3:]
            if str((m or {}).get("content") or "").strip()
        ]
        recent = " ".join(item[:160] for item in tail)
        return f"近轮要点：{recent}" if recent else ""


    @staticmethod
    def _dualChannelEnabled() -> bool:
        """双通道召回开关（B10 解法）：默认开（2026-11-15 转正——探针复测
        输入通道泄漏归零、近轮通道受控命中）；NEUROVA_RECALL_DUAL_CHANNEL=0
        关闭（kill-switch，回到单通道纯输入锚）。"""
        import os as _os

        return _os.environ.get("NEUROVA_RECALL_DUAL_CHANNEL", "1") != "0"


    @staticmethod
    def _historyRowBody(ctx) -> str:
        """池召回行正文（按来源打标）：输入通道加 [历史回忆] 前缀，近轮通道加 [近轮相关] 前缀。"""
        from neurova.context_pool import ContextSource

        if ctx.source == ContextSource.CONVERSATION:
            role_label = "助手" if (ctx.metadata or {}).get("role") == "assistant" else "用户"
            return f"{role_label}: {ctx.content}"
        if ctx.source == ContextSource.MEMORY:
            return f"[记忆] {ctx.content}"
        if ctx.source == ContextSource.EXPERIENCE:
            return f"[经验] {ctx.content}"
        if ctx.source == ContextSource.REFLECTION:
            return f"[反思] {ctx.content}"
        return str(ctx.content)
