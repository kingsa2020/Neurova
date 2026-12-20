# -*- coding: utf-8 -*-
"""ContextOrchestrator 系统提示、技能目录与问题收割。"""
from __future__ import annotations

from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

SKILL_CATALOG_HEADER = "## 可用技能目录"
SKILL_CATALOG_HINT = "可用 $技能名 显式调用完整内容。"


class ContextPromptMixin:
    def _analyze_user_emotion(self, user_input: str) -> Optional[Dict[str, Any]]:
        """分析用户情感并更新长期情感状态机

        根因修复（三处断链）:
        1. 原实现 analyze() 未传 update_state=True → EmotionHubEngine 的 17 情感
           状态机从不累积，长期情感倾向永远为空；
        2. EmotionAnalyzer() 用默认 agent_id="default" → 多 agent 情感状态互相污染；
        3. 返回的分数字典没有 "label" 键，注入点 get("label", "neutral") 恒为 neutral。
        P1-D: 状态流统一经由 EmotionConductionManager（此前零调用骨架），
        使其统计/历史/共情融合能力在主流程中真实生效。
        """
        try:
            from neurova.cognitive_layers.emotion_context_layer.emotion_conduction import (
                get_emotion_conduction_manager,
            )

            agent_id = str(getattr(getattr(self._agent, "config", None), "agent_id", "default") or "default")
            manager = get_emotion_conduction_manager(agent_id)

            # 补课 7：注入 EmotionModule 语义分析器（主分析源收敛，消除
            # hub 关键词表"好"字效应）；memory_manager 缺失自动走 hub 兜底
            memory_manager = getattr(self._agent, "memory_manager", None)
            emotion_module = getattr(memory_manager, "emotion_module", None) if memory_manager else None
            if emotion_module is not None:
                manager.set_emotion_module(emotion_module)

            turn_scores = manager.analyze_text_emotion(user_input)
            if turn_scores:
                manager.update_emotional_state(turn_scores)

            # 本轮主导情感（argmax 分数）
            turn_label = max(turn_scores.items(), key=lambda kv: kv[1])[0] if turn_scores else "neutral"
            turn_intensity = float(turn_scores.get(turn_label, 0.0)) if turn_scores else 0.0

            if not turn_scores:
                # 无情感关键词：仅当长期状态机已有倾向时才注入（纯中性且无历史
                # 时返回 None，避免每轮注入噪音——与旧注入频度契约兼容）
                dominant = manager.get_dominant_emotion()
                if not dominant:
                    return None
                style = manager.apply_emotion_to_style()
                return {
                    "label": "neutral",
                    "intensity": 0.0,
                    "scores": {},
                    "long_term_dominant": dominant,
                    "tone": style.get("tone", "neutral"),
                }

            # 长期状态（状态机已随 update 更新）
            dominant = manager.get_dominant_emotion()
            style = manager.apply_emotion_to_style()

            return {
                "label": turn_label or "neutral",
                "intensity": turn_intensity,
                "scores": turn_scores,
                "long_term_dominant": dominant,
                "tone": style.get("tone", "neutral"),
            }
        except Exception as e:
            logger.debug("情感分析跳过: %s", e)
            return None


    def _collect_pending_questions(self, limit: int = 2) -> list:
        """收集待探索问题注入上下文（注入即 mark_asked 进入冷却，防止重复打扰）

        根因修复: QuestionQueueManager 此前零调用——生成的永无出口。

        E3 移交清偿（教义第 5 条）：本收割点是问题队列的**真消费方**（每轮
        构建上下文时先于管线出队点得手），动机调制必须接在这里才约束真实
        提问频率。与 `post_chat_pipeline._step_proactive_question` 同一口径：
        复用同一个 `resolveMotivationQuestionInterval` 纯函数与常量表（严禁
        第二套逻辑），强度经 `MotivationLedger.snapshot()` 既有口径读取；
        无账本不调制。跨轮记账 `_lastProactiveAskAt` 挂本实例——orchestrator
        由 Agent 构造并随其长驻，与管线侧记账互不覆盖（两处闸门各管各的
        消费点，队列冷却仍由 QuestionQueueManager 统一管）。
        """
        import time as _time

        qm = getattr(self._agent, "question_queue_manager", None)
        if not qm:
            return []
        now = _time.time()
        # 动机调制闸门（与出队点同口径）：低强度 → 拉长最小收割间隔
        intensity: Optional[float] = None
        ledger = getattr(self._agent, "intrinsic_motivation", None)
        if ledger:
            try:
                drives = ledger.snapshot().get("drives", {})
                intensity = (
                    float(drives.get("purpose", {}).get("intensity", 0.5))
                    + float(drives.get("autonomy", {}).get("intensity", 0.5))
                ) / 2.0
            except Exception as e:  # noqa: BLE001 - 取数失败不阻断收割主链
                logger.debug("动机强度读取失败，本轮跳过收割调制: %s", e)
                intensity = None
        from neurova.cognitive_layers.turn_pacing import resolveMotivationQuestionInterval

        min_interval = (
            resolveMotivationQuestionInterval(intensity) if intensity is not None else 0.0
        )
        if now - getattr(self, "_lastProactiveAskAt", 0.0) < min_interval:
            logger.debug(
                "动机调制: 收割点强度 %.3f，最小收割间隔 %.0fs 未到，本轮不收割待探索问题",
                intensity if intensity is not None else -1.0,
                min_interval,
            )
            return []
        items = []
        try:
            for q in qm.get_pending_questions()[:limit]:
                items.append({"id": q.id, "content": q.content})
                qm.mark_asked(q.id)
            if items:
                self._lastProactiveAskAt = now
        except Exception as e:
            logger.debug("收集待探索问题跳过: %s", e)
        return items


    def _liveConstitutionRulesText(self) -> str:
        """无会话快照（无状态调用）时的宪法规则活值。

        E2（四域审计 2026-11-18）：与冻结路径共用同一编译单源
        （constitution_persistence.compileConstitutionRulesSection）——快照与
        活值两条路读同一份规则 JSON、同一套有界渲染，不造第二套口径。
        """
        from neurova.api.endpoints.constitution_persistence import (
            compileConstitutionRulesSection,
        )
        from neurova.context_pool import identityStrings

        return compileConstitutionRulesSection(identityStrings(self._agent)[0])


    def _livePersonalityTraitsText(self) -> str:
        """无会话快照（无状态调用）时的人格特质活值。

        E4（四域审计 2026-11-18）：与冻结路径共用同一编译单源
        （personality_persistence.compilePersonalityTraitsSection）。
        """
        from neurova.api.endpoints.personality_persistence import (
            compilePersonalityTraitsSection,
        )
        from neurova.context_pool import identityStrings

        return compilePersonalityTraitsSection(identityStrings(self._agent)[0])


    def _workspace_docs_section(self) -> str:
        """P0-1：工作区 AGENTS.md 文档树段（根→子目录层级拼接
        + 字节预算截断）；无文档返回空串（调用方零注入，system prompt 零变化）。

        单源约束：build_context（chat_pipeline 实际调用路径）与
        build_system_prompt（工具方法）都必须经由此 helper——时间段/规则段
        曾因双路径各自拼装漂移过，本段从一开始就收敛单源。
        """
        try:
            from neurova.context.workspace_docs import collect_workspace_docs

            docs = collect_workspace_docs(
                str(getattr(self.config, "workspace_path", "") or "")
            )
            if docs:
                return "## 工作区文档（AGENTS.md）\n" + docs
        except Exception:  # noqa: BLE001 - 文档收集失败不阻断 system prompt
            logger.warning("工作区文档收集失败(跳过)", exc_info=True)
        return ""


    def _product_capability_section(self) -> str:
        """工作流意图时注入「无限画布工作流」能力段；非意图回合空串零注入。

        单源约束：与 `_workspace_docs_section` 同纪律——build_context（实际
        调用路径，经 processor_pipeline 的 product_capability 处理器）与
        build_system_prompt（工具方法）都只调本 helper；能力文本与直连工具
        清单的单一事实源在 `neurova.context.product_capability`。
        """
        try:
            from neurova.context.product_capability import workflowCapabilitySection
            from neurova.core.turn_context import get_turn_user_input

            return workflowCapabilitySection(get_turn_user_input())
        except Exception:  # noqa: BLE001 - 能力段失败不阻断 system prompt
            logger.warning("产品能力段构建失败(跳过)", exc_info=True)
            return ""


    def _resolve_recall_flag(self, config_attr: str, settings_key: str) -> bool:
        """技能召回开关三态解析（2026-09-15 SettingPage 收口）。

        agent 显式配置（AgentConfig 非 None）> app_settings advanced 段
        （SettingPage 高级选项卡，默认开）> 存储故障回退 True。
        """
        explicit = getattr(self.config, config_attr, None)
        if explicit is not None:
            return bool(explicit)
        try:
            from neurova.core.app_settings import get_advanced_settings

            return bool(get_advanced_settings().get(settings_key, True))
        except Exception:  # noqa: BLE001 - 设置故障不关闭功能（inline 路径等价可用）
            return True


    def _skill_catalog_section(self) -> str:
        """P0-3 可用技能目录段。

        单源 helper：build_context（实际调用路径）与 build_system_prompt 共用，
        与 _workspace_docs_section 同纪律（防双路径漂移）。目录按**稳定模式**
        渲染（不随轮次输入过滤 paths 技能）——尊重 build_context "system 会话
        内字节稳定"设计；paths 条件激活在工具面 _build_tools_for_llm 按真实
        输入执行。无注册表/无启用技能返回空串（零注入，system prompt 零变化）。

        Wave E：turn skills_off（P2-4 cold 臂）整体压制；provisional 技能软标注
        """
        try:
            from neurova.core.turn_context import get_turn_skills_off

            if get_turn_skills_off():
                return ""
        except Exception:  # noqa: BLE001
            pass
        if not self._resolve_recall_flag("skill_catalog_enabled", "skill_catalog_enabled") or (
            self.skill_registry is None
        ):
            return ""
        try:
            from neurova.skills.skill_injection import render_skill_catalog

            def _onPresent(name: str, view=None) -> None:
                """目录渲染回调：只记呈现账，故障不得改变目录输出。

                账本归轮次技能漏斗单源（turn_context），此处只是写入方之一；
                呈现与派发的归因在 post-chat flush（compute_skill_funnel_update）。
                """
                try:
                    from neurova.core.turn_context import recordTurnSkillPresentation

                    pool, owner = ("agent", "")
                    if view is not None:
                        pool, owner = view.provenance_for(name)
                    recordTurnSkillPresentation(name, pool=pool, owner_key=owner)
                except Exception:  # noqa: BLE001 - 记账故障不影响 prompt 装配
                    pass

            budget = int(getattr(self.config, "skill_catalog_budget_chars", 8000) or 8000)

            # Wave H-W2：轮级可见视图在场 → 目录源 = 三库合并视图（trust 软
            # 标注同视图）；视图缺席回退现状 agent registry + agent 库账本。
            _view = None
            try:
                from neurova.core.turn_context import get_turn_skill_view

                _view = get_turn_skill_view()
            except Exception:  # noqa: BLE001
                _view = None
            if _view is not None:
                catalog = render_skill_catalog(
                    _view.registry_view(), max_chars=budget, trust_lookup=_view.trust_for,
                    on_present=lambda n: _onPresent(n, _view),
                )
                if catalog:
                    return SKILL_CATALOG_HEADER + "\n" + catalog + "\n" + SKILL_CATALOG_HINT
                return ""

            _trust = None
            try:
                from neurova.skills.library_service import agentLibrary

                _tmap = {}
                for _sid, _info in agentLibrary(
                    str(getattr(self.config, "agent_id", "") or "default")
                ).iter_skills():
                    _st = ((_info.get("identity") or {}).get("trust") or {}).get("state")
                    if _st:
                        _tmap[_sid] = _st
                if _tmap:
                    _trust = _tmap.get
            except Exception:  # noqa: BLE001 - 信任读数不可用不影响目录
                _trust = None

            catalog = render_skill_catalog(
                self.skill_registry, max_chars=budget, trust_lookup=_trust,
                on_present=_onPresent,
            )
            if catalog:
                return SKILL_CATALOG_HEADER + "\n" + catalog + "\n" + SKILL_CATALOG_HINT
        except Exception:  # noqa: BLE001 - 目录渲染失败不阻断 system prompt
            logger.warning("技能目录渲染失败(跳过)", exc_info=True)
        return ""


    def _directivesMissionSection(self) -> str:
        """HS-15：当前作用域生效的硬性指令与使命段（单源渲染，未配置返回空串）。

        - 作用域由 agent_id + manager.memoryScope() + turn chat_scope 推出；
        - 无 manager / 无持久连接 / 无配置时返回空串（上下文逐字节同旧）；
        - 硬规则由 directives_mission 单源检测与软性格/底设的冲突并显式报告。
        """
        try:
            manager = getattr(getattr(self, "_agent", None), "memory_manager", None)
            if manager is None or getattr(manager, "_persist_conn", None) is None:
                return ""
            agentId = str(getattr(manager, "_agent_id", "") or "")
            scopePair = manager.memoryScope() if callable(getattr(manager, "memoryScope", None)) else ("", "")
            neuserId, userId = str(scopePair[0] or ""), str(scopePair[1] or "")
            try:
                from neurova.core.turn_context import get_turn_chat_scope

                chatScope = str(get_turn_chat_scope() or "direct")
            except Exception:  # noqa: BLE001
                chatScope = "direct"
            if not agentId or not neuserId or not userId:
                return ""
            from neurova.cognitive_layers.memory_layer.directives_mission import (
                resolveDirectivesForTurn,
            )

            resolved = resolveDirectivesForTurn(
                manager,
                scope=(agentId, neuserId, userId, chatScope),
                tags=None,
                personality=str(getattr(self, "personality", "") or ""),
                soul=str(getattr(self, "soul", "") or ""),
            )
            return str(resolved.get("section") or "")
        except Exception as exc:  # noqa: BLE001 - 读取失败不阻断系统提示
            logger.debug("硬规则段读取跳过: %s", exc)
            return ""

    def build_system_prompt(self, tools_desc: str = "") -> str:
        """构建系统提示（Phase 6.5: 统一行为规则配置）。

        使用配置的行为规则，确保 build_system_prompt() 和 chat() 中的
        developer_instructions 保持一致。

        Bug T-1 修复:在 prompt 末尾注入当前时间上下文,避免 LLM 误用训练截止日期。
        批次 C：与 build_context 主链同步追加恒定规则段（双路径一致）。
        """
        parts = [self.soul]

        # HS-15：硬规则与使命段位于软性格段之前（硬规则优先于软性格；未配置零注入）
        directivesSection = self._directivesMissionSection()
        if directivesSection:
            parts.append("\n\n" + directivesSection)

        if self.personality:
            parts.append("\n\n## 性格特征\n" + self.personality)

        # 添加宪法/行为准则
        if self.config.constitution:
            parts.append("\n\n## 行为准则（宪法）\n" + self.config.constitution)

        from neurova.context.rules_sections import BEHAVIOR_RULES_HEADER, build_all_sections

        parts.append(
            "\n\n"
            + build_all_sections(workspace_path=str(getattr(self.config, "workspace_path", "") or ""))
        )

        # P0-1：工作区 AGENTS.md 文档树——单源 helper，
        # 与 build_context 主链共用（防双路径漂移）
        workspace_section = self._workspace_docs_section()
        if workspace_section:
            parts.append("\n\n" + workspace_section)

        # 产品能力段（工作流意图时）：与 build_context 主链同单源 helper
        capability_section = self._product_capability_section()
        if capability_section:
            parts.append("\n\n" + capability_section)

        # P0-3：可用技能目录段——同单源 helper
        catalog_section = self._skill_catalog_section()
        if catalog_section:
            parts.append("\n\n" + catalog_section)

        # 使用配置的行为规则
        if self.config.behavior_rules:
            parts.append("\n\n" + BEHAVIOR_RULES_HEADER + "\n")
            parts.extend(self.config.behavior_rules)

        if tools_desc:
            parts.append("\n\n## 可用工具\n" + tools_desc)

        # Bug T-1 修复:注入当前时间上下文(避免 LLM 误用训练截止日期回答时间问题)
        # 动态读取系统时间,每次调用 build_system_prompt 都反映当前时刻。
        parts.append(self._build_current_time_section())

        return "\n".join(parts)


    def _get_local_timezone_name(self) -> str:
        """获取本地时区 IANA 名称(供 _build_current_time_section 使用)。

        优先级:
        1. 环境变量 TZ(用户显式设置)
        2. Windows 注册表 / /etc/localtime 软链(系统默认)
        3. 回退到 Asia/Shanghai(中国用户默认)
        """
        import os

        # 1. 环境变量
        env_tz = os.environ.get("TZ")
        if env_tz:
            return env_tz

        # 2. 尝试从系统获取
        try:
            import time as _time
            # time.tzname 返回 (标准时区名, 夏令时时区名),如 ('中国标准时间', '中国夏令时')
            # 这些不是 IANA 名称,但我们可以映射常见情况
            tzname = _time.tzname[0] if _time.tzname else ""
            if "China" in tzname or "中国" in tzname or "PRC" in tzname:
                return "Asia/Shanghai"
            if "Tokyo" in tzname or "Japan" in tzname or "日本" in tzname:
                return "Asia/Tokyo"
            if "Seoul" in tzname or "Korea" in tzname or "韩国" in tzname:
                return "Asia/Seoul"
            # 其他情况:用 UTC 偏移推断
            offset_sec = -_time.timezone if not _time.daylight else -_time.altzone
            offset_hours = offset_sec / 3600
            if offset_hours == 8:
                return "Asia/Shanghai"
            if offset_hours == 9:
                return "Asia/Tokyo"
            if offset_hours == 0:
                return "UTC"
            if offset_hours == -5:
                return "America/New_York"
            if offset_hours == -8:
                return "America/Los_Angeles"
        except Exception:
            pass

        # 3. 回退到中国默认时区(本项目主要用户群体)
        return "Asia/Shanghai"
