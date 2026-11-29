# -*- coding: utf-8 -*-
"""ChatPipeline 工具记忆、执行反馈与技能合成。"""
from typing import Optional

from neurova.agent.chat_context import ChatContext
from neurova.agent.tool_execution_manager import ExecutionStatus, TimeoutStrategy
from neurova.core.logger import get_logger

logger = get_logger(__name__)


class ChatToolingMixin:
    """工具单次执行、失败反馈与能力缺口闭环。"""

    async def _check_tool_memory(self, ctx: ChatContext):
        """ToolMemory 条件反射式工具记忆检查"""
        # B4 闭环审计修复：命令分发已直达执行同一输入 → 跳过肌肉记忆匹配，
        # 防止同一输入触发第二次自动执行（双执行）。读 ctx 轮次态（实例标志
        # 会在分发后/LLM 前异常时滞留，导致后续轮次肌肉记忆被永久跳过）
        if isinstance(ctx.metadata, dict) and ctx.metadata.get("command_dispatched"):
            return
        if not self.tool_memory:
            return

        try:
            ctx.tool_memory_result, ctx.tool_decision = self.tool_memory.check_tool_memory(ctx.user_input)
            if not ctx.tool_memory_result:
                return

            logger.info(
                f"ToolMemory 命中: {ctx.tool_memory_result.get('tool_name')} "
                f"(置信度={ctx.tool_memory_result.get('confidence', 0):.2f}, "
                f"决策={ctx.tool_decision})"
            )

            if ctx.tool_decision == "auto_execute":
                await self._auto_execute_tool(ctx)

        except Exception as e:
            logger.warning("ToolMemory 检查失败: %s", e)

    async def _auto_execute_tool(self, ctx: ChatContext):
        """自动执行肌肉记忆工具（使用 ToolExecutionManager 深度模块）"""
        tool_name = ctx.tool_memory_result.get("tool_name")
        confidence = ctx.tool_memory_result.get("confidence", 0)

        # P-D 修复：移除原 0.7 硬门。
        # 决策阈值已由 check_tool_memory 的 dynamic_threshold 单源裁定
        # （RSI 可调）；此处再设 0.7 会形成调参死区（RSI 把阈值调到 0.7
        # 以下时本门仍然拦截，闭环失效）。
        logger.info("自动执行工具: %s (使用 ToolExecutionManager)", tool_name)

        try:
            # 通过 ToolExecutionManager 执行工具
            execution_context = await self.tool_execution_manager.execute(
                tool_name=tool_name,
                params=ctx.tool_memory_result.get("tool_params", {}),
                user_input=ctx.user_input,
                executor=self.tool_executor,
                timeout=5.0,  # 默认5秒超时
                strategy=TimeoutStrategy.STRICT,
                max_retries=3,
                metadata={
                    "source": "muscle_memory",
                    "confidence": confidence,
                    "session_id": ctx.session_id,
                },
                callback=self._on_tool_execution_status_change,
            )

            # 检查执行结果：成败由**执行器给出的判据**裁定（结果里的 success），
            # 调用生命周期只用来分派非终态（超时 / 取消 / 异常）。
            ctx.auto_execute_result = execution_context.result
            if execution_context.status == ExecutionStatus.TIMEOUT:
                logger.warning("工具自动执行超时: %s (>%ss)", tool_name, execution_context.timeout)
                ctx.tool_decision = "timeout"
                await self._report_tool_outcome(tool_name, ctx, execution_context)
            elif execution_context.status == ExecutionStatus.CANCELLED:
                logger.warning("工具自动执行被取消: %s", tool_name)
                ctx.tool_decision = "cancelled"
                await self._report_tool_outcome(tool_name, ctx, execution_context)
            elif execution_context.status == ExecutionStatus.COMPLETED:
                # 判据只在结果里读一次：`{"error": …}` 的原生工具结果、判据缺席、
                # 以及超时补写的 `success=False`，在这里是同一个分支。
                if self._succeeded(execution_context.result) is True:
                    logger.info("工具自动执行成功: %s", tool_name)
                    ctx.tool_decision = "auto_executed"
                    await self._record_tool_outcome(tool_name, ctx, success=True)
                else:
                    ctx.tool_decision = "failed"
                    await self._report_tool_outcome(tool_name, ctx, execution_context)
            else:
                # FAILED / 未知状态：同样按失败回流，不再各写一份分支。
                logger.warning("工具自动执行失败: %s, 状态: %s", tool_name, execution_context.status)
                ctx.tool_decision = "failed"
                await self._report_tool_outcome(tool_name, ctx, execution_context)

        except Exception as e:
            logger.error("工具自动执行异常: %s, 错误: %s", tool_name, e)
            ctx.tool_decision = "failed"
            ctx.auto_execute_result = {"status": "failure", "error": str(e), "success": False}
            await self._record_tool_outcome(tool_name, ctx, success=False, error_msg=str(e))

    def _succeeded(self, result) -> Optional[bool]:
        """本次工具执行是否成功：读**执行器产出的判据**，读不到返回 None。

        优先读 `ToolExecutionManager.execute()` 随结果落下的 `success`
        （生产端已经从执行器的 `_result_is_success` 归一过一次）；兜底读
        执行器的同一判据，以及信封式 `{"status": "success"}` 的老形状。
        """
        if not isinstance(result, dict):
            return None
        if isinstance(result.get("success"), bool):
            return result["success"]
        if "status" in result:
            return result.get("status") == "success"
        judge = getattr(self.tool_executor, "_result_is_success", None)
        if callable(judge):
            try:
                return bool(judge(result))
            except Exception as e:  # noqa: BLE001 - 判据异常不得伪装成成功
                logger.warning("工具成败判据抛异常，按失败处置: %s", e, exc_info=True)
                return False
        return None

    async def _report_tool_outcome(self, tool_name: str, ctx: ChatContext, execution_context):
        """失败/超时/取消统一出口：写出可读结果 + 记失败教训（成败信号回流）。"""
        error_msg = ""
        if isinstance(ctx.auto_execute_result, dict):
            error_msg = ctx.auto_execute_result.get("error") or ""
        error_msg = error_msg or execution_context.error or f"工具执行未成功（状态: {execution_context.status.value}）"
        logger.warning("工具自动执行失败: %s, 错误: %s", tool_name, error_msg)
        ctx.auto_execute_result = {"status": "failure", "error": error_msg, "success": False}
        await self._record_tool_outcome(tool_name, ctx, success=False, error_msg=error_msg)

    async def _record_tool_outcome(self, tool_name: str, ctx: ChatContext,
                                   success: bool, error_msg: str = ""):
        """把这一轮的成败回流（M1：记账单源在 on_tool_executed 咽喉）。

        成功侧不再另记一笔——自动执行链经 ToolExecutor.execute_tool 的
        finally 统一进 on_tool_executed → record_tool_usage → 肌肉记忆，
        本函数若再记一次，同一指纹一次成功连击 +2，固化阈值（2）被一次
        成功击穿。失败侧除咽喉记账外，另走失败教训（反思日志 + 降级）。
        落盘失败不得影响本轮结论，但必须出声（不静默吞异常）。
        """
        if success:
            return
        try:
            await self._record_tool_failure(tool_name, ctx.user_input, error_msg)
        except Exception as e:
            logger.warning("工具成败回流到肌肉记忆失败（不影响本轮结论）: %s", e, exc_info=True)

    def _on_tool_execution_status_change(self, event):
        """工具执行状态变更回调"""
        logger.debug("工具执行状态变更: %s %s -> %s", event.context_id, event.old_status.value, event.new_status.value)

    async def _record_tool_failure(self, tool_name: str, user_input: str, error_msg: str):
        """记录工具失败教训"""
        try:
            await self._agent.record_tool_failure_lesson(tool_name, user_input, error_msg)
        except Exception as e:
            logger.warning(f"记录工具失败教训时出错: {tool_name}, 错误: {e}", exc_info=True)

    async def _check_skill_acquisition(self, ctx: ChatContext):
        """主动技能获取检查

        ADR 0012 修复:
        - 正确 await analyze_task（async def）
        - 对齐返回字段：skills_needed / auto_acquire
        - except 用 logger.exception 记录完整 traceback，非静默吞掉
        """
        if not self.skill_manager or not self.skill_manager.auto_acquire:
            return

        try:
            result = await self.skill_manager.analyze_task(ctx.user_input)
            if not result:
                return

            skills_needed = result.get("skills_needed", [])
            auto_acquire = result.get("auto_acquire", False)

            if auto_acquire and skills_needed:
                acquired = [r.get("skill_name") for r in skills_needed if isinstance(r, dict) and r.get("success")]
                if acquired:
                    logger.info("主动技能获取: 成功安装 %s 个技能 %s", len(acquired), acquired)
                else:
                    _missing_skills = [
                        r.get("skill_name") for r in skills_needed if isinstance(r, dict)
                    ]
                    logger.info("需要技能: %s，但未在市场中找到", _missing_skills)
                    # [BUGFIX] 市场未命中时，不应仅记录日志后放弃：回退到 NL 合成自主创建。
                    # 此前 `_check_nl_synthesis` 被 `skill_manager.auto_acquire` 互斥屏蔽，
                    # 导致「查询到所需技能结构但市场无此技能」时既不获取、也不合成——agent
                    # 永远无法自主创建工具/技能。这里用 force=True 显式绕过该守卫。
                    #
                    # T-03 之后入口判据是**能力缺口**，故本分支必须**就地投递**缺口信号：
                    # 这里才是真正知道"这条能力取不到"的生产点（读数来自市场返回，
                    # 不重算）。只记日志不投信号，回退调用就会被入口的
                    # `detectCapabilityGap()` 读到空而直接 return —— 回退成死路
                    # （`force=True` 此时只绕开了 auto_acquire 互斥，绕不开缺口判据）。
                    # 类别复用既有 S3（能力检索零命中），不新增第四类信号。
                    from neurova.agent.capability_gap import (
                        GAP_CATALOG_MISS,
                        recordCapabilityGap,
                    )

                    recordCapabilityGap(
                        GAP_CATALOG_MISS,
                        {"surface": "skill_market", "skills": _missing_skills},
                        str(ctx.session_id or ""),
                    )
                    await self._check_nl_synthesis(ctx, force=True)
        except Exception:
            logger.exception("主动技能获取检查失败")

    async def _check_nl_synthesis(self, ctx: ChatContext, force: bool = False):
        """NL 工具合成检查

        Args:
            ctx: 对话上下文
            force: 为 True 时忽略 auto_acquire 互斥守卫，用于「主动技能获取未命中」
                时的自主创建回退（见 `_check_skill_acquisition`）。
        """
        if not self.tool_synthesizer:
            return
        if not force and self.skill_manager and self.skill_manager.auto_acquire:
            return

        try:
            # 入口判据由**用户措辞关键词**改为**能力缺口**（T-03）。
            # 老判据的病灶：事故三轮原话（"还有这个 你看看有什么信息可以提炼"
            # "继续补充" "出什么问题了？继续任务"）零命中，而模型确实缺一条
            # 读 SQLite 的能力 —— 入口只对"用户说得像不像命令"敏感，
            # 对"确实缺能力"不敏感。缺口信号单源在 `agent/capability_gap.py`。
            from neurova.agent.capability_gap import detectCapabilityGap

            # 附件缺口（S1）由注入步在生产点投递（那里才知道抽取结果），
            # 此处只消费判据。
            gap = detectCapabilityGap()
            # 只看 capability 族：harness 族（假完成/环停滞）是环节证据，不是"缺一条工具"。
            # 把它一起喂给自主合成，就是在给"环推不完"造更多没人用的工具——同根因的另一种坏法。
            if not gap.capabilityKinds:
                return

            logger.info("[能力缺口] 驱动自主创建：kinds=%s（harness 族不参与：%s）",
                        gap.capabilityKinds, gap.harnessKinds)

            skill_registry = getattr(self._agent, "_skill_registry", None)
            has_tool = False
            # Bug A-1 修复 [HIGH]: 原代码 `kw in s.name.lower() for kw in ctx.user_input.lower().split()`
            # 有两个问题:
            # 1. CJK tokenization: split() 对中文不分词，"搜索用户数据" 整段一个词，
            # "搜索用户数据" in "search_tool" 永远 False
            # 2. 方向反了: 应检查 skill 的关键词是否在 user_input 中，而非反过来
            # （skill name 通常是英文如 "search_tool"，user_input 通常是中文如 "搜索用户数据"）
            # 修复: 双向匹配——英文 token 保留原方向（user_input 词在 skill 文本中），
            # CJK 关键词反向匹配（skill 文本中的中文词在 user_input 中），
            # 与 N-10 修复方式一致（子串匹配）。
            # 注意: 用 `is not None` 而非真值检查——SkillRegistry 定义了 __len__，
            # 空注册表时 bool(registry)==False（与 N-1 同一根因）。
            if skill_registry is not None:
                user_input_lower = ctx.user_input.lower()
                has_tool = any(
                    self._skill_keywords_match_input(s, user_input_lower)
                    for s in skill_registry.list_skills()
                )

            if not has_tool:
                # Bug T-1 修复: synthesize 签名是 (description, context=None)，
                # 原代码传 author_id 不存在该参数 → TypeError 被外层 except 吞掉，NL 合成永远失败
                synth_result = self.tool_synthesizer.synthesize(
                    description=ctx.user_input,
                    context={"author_id": self.config.agent_id},
                )
                # Bug T-2 修复: ToolSynthesisResult 无 stage/tool/confidence 字段，
                # 它们在 synthesized_tool 上；且 SynthesisStage.COMPLETED.value == "completed"（小写）
                # 工单 014：调用方判据同步收紧。产物存在但未真正通过（低置信落
                # PENDING_REVIEW，或 success 与 stage 自相矛盾）一律不注册且必须留痕
                # ——原实现只看两个字段就静默跳过，看不出"门拦了"还是"根本没门"。
                from neurova.evolution.nl_synthesizer import SynthesisStage

                _tool = getattr(synth_result, "synthesized_tool", None) if synth_result else None
                if _tool is not None and not (
                    synth_result.success and _tool.stage is SynthesisStage.COMPLETED
                ):
                    logger.info(
                        "NL 合成产物未过闸，不注册: %s stage=%s confidence=%.2f",
                        getattr(_tool, "name", ""), _tool.stage.value, _tool.confidence,
                    )
                    return
                if synth_result and synth_result.success and synth_result.synthesized_tool:
                    tool = synth_result.synthesized_tool
                    if tool.stage.value == "completed":
                        # P1-6：合成产物注册前过提示注入扫描（用户输入即描述，
                        # 注入内容可借 NL 合成进入工具清单——fail-closed）
                        from neurova.skills.skill_install_gate import scan_text_for_injection
                        from neurova.security.skill_scanner import findingLocator

                        _scan = scan_text_for_injection(
                            f"{getattr(tool, 'name', '')} {getattr(tool, 'description', '')}",
                            source=f"nl_synthesis:{getattr(tool, 'name', '')}",
                        )
                        if _scan["blocked"]:
                            blockedHits = []
                            for hit in _scan["findings"][:3]:
                                locator = findingLocator(hit)
                                blockedHits.append(
                                    hit.get("rule_id", "") + ("@" + locator if locator else ""))
                            logger.warning(
                                "NL工具合成被注入扫描拦截: %s (%s)",
                                getattr(tool, 'name', ''),
                                "; ".join(blockedHits),
                            )
                            return
                        logger.info(
                            "NL工具合成: %s (置信度=%.2f)",
                            tool.name,
                            tool.confidence,
                        )
                        # Bug N-1 修复 [CRITICAL]: 原代码合成成功后只 log，从不注册。
                        # 导致每次相同请求都重新合成，且合成出的工具永远无法被 agent
                        # 发现和调用——整个 NL 合成管线是死代码。
                        # 修复: 将 SynthesizedTool 转为 Skill manifest 并注册到
                        # skill_registry，使后续轮次可通过 list_skills/get_skill 发现。
                        # 注意: 用 `is not None` 而非真值检查——SkillRegistry 定义了
                        # __len__，空注册表时 bool(registry)==False，会导致空注册表时
                        # 跳过注册（恰好是最需要注册的场景）。
                        if skill_registry is not None:
                            self._register_synthesized_tool(skill_registry, tool)
        except Exception:
            logger.exception("NL工具合成检查失败")

    def _skill_keywords_match_input(self, skill, user_input_lower: str) -> bool:
        """检查 skill 的关键词是否出现在 user_input 中（兼容 CJK）。

        Bug A-1: 原代码 `kw in s.name.lower() for kw in ctx.user_input.lower().split()`
        方向反了且 CJK 不分词。本方法实现双向匹配：

        1. 英文 token 匹配（保留原方向）: user_input 中的英文词出现在 skill 文本中
        2. CJK 关键词匹配（反向）: skill 文本中的中文关键词出现在 user_input 中

        Args:
            skill: Skill manifest 对象（含 name/description）
            user_input_lower: 已小写的用户输入

        Returns:
            bool: 是否匹配
        """
        import re

        # 收集 skill 的文本字段
        texts = []
        if skill.name:
            texts.append(skill.name.lower())
        if skill.description:
            texts.append(skill.description.lower())
        skill_text = " ".join(texts)

        # 1. 英文 token 匹配（原逻辑: user_input 的英文词在 skill 文本中）
        for kw in user_input_lower.split():
            if kw and len(kw) >= 3 and re.search(r"[a-z]", kw) and kw in skill_text:
                return True

        # 2. CJK 关键词双向子串匹配（与 N-10 修复方式一致）
        # 从 skill_text 中找中文关键词，检查是否在 user_input 中
        cjk_keywords = [
            "搜索", "查找", "查询", "读取", "写入", "处理", "分析",
            "生成", "获取", "创建", "下载", "转换", "文件", "数据",
            "图片", "文本", "网页", "数据库", "接口", "任务", "用户",
        ]
        for kw in cjk_keywords:
            if kw in skill_text and kw in user_input_lower:
                return True

        return False

    def _register_synthesized_tool(self, skill_registry, synthesized_tool):
        """将合成的工具注册到 skill_registry。

        Bug N-1: 将 SynthesizedTool 转为 Skill manifest 并注册，使后续轮次
        可通过 list_skills/get_skill 发现已合成的工具，避免重复合成。

        Args:
            skill_registry: SkillRegistry 实例
            synthesized_tool: SynthesizedTool 实例
        """
        from pathlib import Path

        from neurova.skills.models import Skill, SkillSource

        manifest = Skill(
            id=synthesized_tool.tool_id or synthesized_tool.name,
            name=synthesized_tool.name,
            description=synthesized_tool.description,
            source=SkillSource.LOCAL,
            config={
                "parameters_schema": synthesized_tool.parameters_schema,
                "tool_sequence": synthesized_tool.tool_sequence,
                "confidence": synthesized_tool.confidence,
                "category": synthesized_tool.category,
                "synthesized": True,
            },
        )
        from neurova.skills.creation_governance import publish_automatic

        result = publish_automatic(self._agentLibrary(self.config.agent_id), skill_registry, manifest)
        if not result.get("success"):
            logger.info("合成技能未发布 %s: %s", manifest.id, result.get("error"))
        return result
