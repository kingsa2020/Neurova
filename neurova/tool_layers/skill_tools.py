# -*- coding: utf-8 -*-
"""技能创建与发现工具族。"""
import json
from typing import Dict, Optional

from neurova.core.logger import get_logger
from neurova.tool_layers.tool_unsupported import ToolUnsupportedError

logger = get_logger(__name__)

__all__ = ["SkillToolsMixin"]


class SkillToolsMixin:
    async def _execute_create_skill(self, params: Dict) -> Dict:
        """让 LLM 主动创建可复用技能（一组工具步骤的封装）。

        创建后立即通过 SkillRegistry.register_skill 注册，借助
        ToolSequenceSkill 的执行体解释器立刻可被调用——下一轮 LLM
        就能在工具列表中看到这个技能并直接调用。
        """
        from types import SimpleNamespace

        name = (params.get("name") or "").strip()
        description = (params.get("description") or "").strip()
        steps = params.get("steps")
        if not name or not description or not steps:
            missing = [
                k
                for k, v in (
                    ("name", name),
                    ("description", description),
                    ("steps", steps),
                )
                if not v
            ]
            return {"error": f"create_skill 缺少必填参数: {', '.join(missing)}"}
        if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
            return {"error": "create_skill.steps 必须是对象列表"}

        tool_sequence: list = []
        for idx, step in enumerate(steps):
            step_name = step.get("name")
            step_params = step.get("params") or {}
            if not step_name or not isinstance(step_params, dict):
                return {
                    "error": f"第 {idx} 步格式错误：必须包含 name 字段和 params 对象"
                }
            tool_sequence.append({"tool": step_name, "params": step_params})

        # 注入扫描：name/description/
        # 步骤参数拼成受检文本过 PromptInjectionAnalyzer（中英双语 11 签名）。
        # fail-closed：扫描器异常视为发现风险（拒绝优于静默放行）
        scanned_text = "\n".join(
            [name, description]
            + [f"{s.get('tool', '')} {json.dumps(s.get('params') or {}, ensure_ascii=False)}" for s in tool_sequence]
        )
        try:
            from neurova.security.skill_scanner import PromptInjectionAnalyzer, SkillFile

            findings = PromptInjectionAnalyzer().analyze(
                SkillFile(path=f"create_skill/{name}", content=scanned_text, file_type="prompt")
            )
            if findings:
                top = findings[0]
                return {
                    "error": (
                        f"create_skill 拒绝：检测到提示注入风险 "
                        f"[{top.rule_id}] {top.message}（证据: {top.evidence[:80]}）"
                    )
                }
        except Exception as scan_error:
            if isinstance(scan_error, ImportError):
                # U12：扫描器缺失是部署错误——保持 fail-closed（绝不静默放行），
                # 但以结构化拒绝暴露，不再让裸 ImportError 逸出执行边界。
                # （isinstance 覆盖 ModuleNotFoundError 子类；原 `type().__name__`
                # 精确匹配会把子类漏进泛化分支。）
                raise ToolUnsupportedError(
                    "提示注入扫描器未装配（neurova.security.skill_scanner 缺失），"
                    "create_skill 能力在本部署不可用",
                ) from scan_error
            return {"error": f"create_skill 拒绝：注入扫描器异常（fail-closed）: {scan_error}"}

        # P0-4：create_skill 自动产出与行为一致的声明——步进用到的工具
        # 全部白名单化（声明=实际能力面，安装语义与调用语义对齐）。
        # 未分类平台工具（memory_search 等）不受能力面约束，无需列出。
        try:
            from neurova.skills.permissions import tool_category

            declared_tools = sorted({
                s.get("tool") for s in tool_sequence
                if s.get("tool") and tool_category(s.get("tool")) is not None
            })
        except Exception:
            declared_tools = []
        permissions = {"tools": {"enabled": True, "allow": declared_tools}} if declared_tools else None

        # §5.6 自创工具标准：序列技能的可重现性=每一步都可重现（与行为一致，
        # 同 P0-4 permissions 声明哲学）；任一突变/不可重现步 → 整体 False。
        from neurova.builtin_tools import is_builtin_tool_reproducible

        skill_reproducible = all(
            is_builtin_tool_reproducible(s["tool"]) for s in tool_sequence
        ) if tool_sequence else False

        manifest = SimpleNamespace(
            name=name,
            id=name,
            description=description,
            permissions=permissions,
            config={
                "tool_sequence": tool_sequence,
                "source": "llm_created",
                "reproducible": skill_reproducible,
                **({"permissions": permissions} if permissions else {}),
            },
        )
        registry = getattr(self._agent, "_skill_registry", None)
        if registry is None:
            return {"error": "当前 Agent 尚未初始化 SkillRegistry"}
        from neurova.skills.creation_governance import publish_automatic
        from neurova.skills.library_service import agentLibrary

        result = publish_automatic(agentLibrary(
            getattr(self._agent.config, "agent_id", "") or "default"
        ), registry, manifest)
        return {**result, "step_count": len(tool_sequence)}

    async def _execute_discover_skills(self, params: Dict) -> Dict:
        """DiscoverSkills。

        元数据检索面：返回候选技能的 name/description/how_to_invoke，**绝不
        返回指令正文**（正文唯一通道=$mention 注入 / 用户显式调用）。打分=
        关键词档恒在 + 语义档 best-effort（引擎/设置故障静默缺席）；零命中
        如实返回空清单+提示，不硬凑。
        """
        query = str((params or {}).get("query") or "").strip()
        if not query:
            return {"error": "缺少 query 参数"}
        try:
            limit = max(1, min(20, int((params or {}).get("limit") or 5)))
        except (TypeError, ValueError):
            limit = 5
        if not self._skill_registry:
            return {"query": query, "results": [], "note": "技能注册表未初始化"}

        from neurova.skill_system.compat import unpack_skill
        from neurova.skills.skill_injection import score_skill_for_query

        ranked = []
        unpacked = {}
        # Wave H-W2：发现面同样受轮级可见集约束（不泄露他人私库技能名/描述）
        _view = None
        try:
            from neurova.core.turn_context import get_turn_skill_view as _gsv

            _view = _gsv()
        except Exception:  # noqa: BLE001
            _view = None
        for name, raw in self._skill_registry.skills.items():
            if _view is not None and not _view.invocable(name):
                continue
            skill = unpack_skill(raw)
            cfg = getattr(skill, "config", None)
            if isinstance(cfg, dict) and cfg.get("model_invocable") is False:
                continue
            unpacked[name] = skill
            ranked.append([name, score_skill_for_query(skill, query)])

        # 语义档 best-effort（与工具面阶梯同源缓存；失败静默降级关键词档）
        try:
            _uid, _aid = self._agent_identity()
            _agent_id = str(_aid or "default")
            from neurova.context.orchestrator_tools import _VECTOR_CACHES
            from neurova.skills.skill_semantics import SkillVectorCache
            from neurova.core import vector_math
            from neurova.skills.skill_semantics import skill_semantic_text

            cache = _VECTOR_CACHES.get(_agent_id)
            if cache is None:
                from pathlib import Path as _P

                from neurova.core.agent_workspaces import get_agent_skills_dir

                cache = SkillVectorCache(
                    cache_file=_P(get_agent_skills_dir(str(_agent_id)) / "embeddings.json")
                )
                _VECTOR_CACHES[_agent_id] = cache
            qvec = cache.encode_query(query)
            if qvec is not None:
                vecs = cache.vectors_for(unpacked)
                for row in ranked:
                    vec = vecs.get(row[0])
                    if vec is not None:
                        cos = vector_math.cosineSimilarity(qvec, vec)
                        if cos >= 0.15:
                            row[1] += cos
        except Exception as sem_err:  # noqa: BLE001 - 语义档是增强
            logger.debug("discover_skills 语义档降级: %s", sem_err)

        ranked.sort(key=lambda r: r[1], reverse=True)
        hits = [r for r in ranked if r[1] > 0][:limit]
        results = [
            {
                "name": name,
                "description": str(getattr(unpacked[name], "description", "") or "")[:250],
                "how_to_invoke": f"${name}",
            }
            for name, _score in hits
        ]
        note = (
            "无匹配技能。" if not results else "用 $名称 加载完整指令后按其执行。"
        )
        return {"query": query, "results": results, "note": note}

    async def execute_skill_tool(self, skill_name: str, params: Dict, context: Optional[Dict] = None) -> Dict:
        """
        执行 Skill 工具

        Args:
            skill_name: Skill 名称
            params: 参数
            context: 上下文

        Returns:
            执行结果
        """
        if not self._skill_registry:
            return {"error": "Skill 注册表未初始化"}

        # P0-1 质量漏斗（turn_context 轮次账本）：本函数是全部技能执行路径
        # （chat 主链/审批重放/子代理）的唯一咽喉，三处记账：
        # 查无此技能 → selection 无 application；进入 execute_skill → applied；
        # 异常 → applied（执行确已尝试）ok=False。回合成败归因在
        # PostChatPipeline flush（兜底完成不计功），此处不判任务完成。
        from neurova.core.turn_context import record_turn_skill_funnel

        # Wave H-W2 轮级可见门：视图在场时，视图外执行体拒绝执行（跨用户
        # 私库点名调用面的根治——registry 是执行体池，可见集才是授权面），
        # 且不入账（不可见技能不产生账本噪声）。账本 provenance 同样取自
        # 视图：命中的副本属哪库，账就记到哪库（flush 按库路由，W1 就位）。
        _view = None
        try:
            from neurova.core.turn_context import get_turn_skill_view

            _view = get_turn_skill_view()
        except Exception:  # noqa: BLE001
            _view = None

        def _prov(name: str):
            if _view is not None:
                return _view.provenance_for(name)
            return ("agent", "")

        if _view is not None and not _view.invocable(skill_name):
            logger.warning("技能 %s 不在本轮可见集，执行被拒（Wave H-W2）", skill_name)
            return {"error": f"Skill {skill_name} 在当前会话不可用"}

        # 漏斗账本局部态：id 先取 skill_name（查无此技能/异常早于对象解析时
        # 仍有可记账身份），applied 仅在确已进入执行作用域后置真
        _funnel_id = skill_name
        _funnel_applied = False
        try:
            # 获取 Skill——经协议声明的唯一取键口 get_skill（工单 014）。
            # 此处曾直接 `skills.get(skill_name)`：只认 name 的第二套键域，
            # 进化侧按身份键（skill_id）点名时恒判"不存在"。类 B 退役后
            # "get_skill 可能是协程"的歧义不再存在（残留处理 2026-09-13）。
            skill = self._skill_registry.get_skill(skill_name)
            if not skill:
                _p, _o = _prov(skill_name)
                record_turn_skill_funnel(skill_name, applied=False, ok=False, pool=_p, owner_key=_o)
                return {"error": f"Skill {skill_name} 不存在"}

            # Wave G-2：身份解析单源（skill_contract）；fallback 用派发键名
            from neurova.skills.skill_contract import resolve_skill_identity as _resolve_id

            _funnel_id = _resolve_id(skill, fallback=skill_name)

            # B3（工具面审计）：依赖前置声明（config.requires.bins）——声明的外部
            # 可执行文件缺失时快速失败并提示安装，而非运行时以晦涩的
            # FileNotFoundError/命令不存在失败。缺失不阻断执行（声明缺失≠
            # 环境必缺），只在结果中附依赖警告供模型/用户决策。
            _deps_warning = ""
            try:
                import shutil as _shutil

                _requires = (getattr(skill, "config", {}) or {}).get("requires") or {}
                _missing = [
                    b for b in (_requires.get("bins") or [])
                    if isinstance(b, str) and not _shutil.which(b)
                ]
                if _missing:
                    _deps_warning = (
                        f"⚠️ 技能依赖的外部命令缺失: {', '.join(_missing)}——"
                        "请先安装，否则本技能步骤可能失败"
                    )
                    logger.warning("技能 %s 缺依赖: %s", skill_name, _missing)
            except Exception as _dep_err:
                logger.debug("技能依赖检查跳过: %s", _dep_err)

            # P0-4：技能执行期间挂载声明式权限作用域——治理预检
            # （_governance_precheck）对 skill 内的工具调用按声明仲裁
            from neurova.skills.permissions import parse_permissions, skill_permission_scope

            _perm = parse_permissions(getattr(skill, "config", {}).get("permissions"))
            _funnel_applied = True
            with skill_permission_scope(_perm):
                # 沙箱根注入（2026-09-08 相对路径乱放根因修复）：file_operation
                # 的相对路径必须落在 agent 工作区。在 execute_skill_tool 咽喉处
                # 注入（服务端赋值覆盖 LLM 伪造的同名参数，同 _caller_user_id
                # 防线），覆盖 chat 主链与审批重放等全部 skill 执行路径。
                # 成员资格与解析口径**一律走单源 helper**：此前这里自带
                # `skill_name == "file_operation"` 判定与一份 `_workspace_base()`
                # 解析，而 helper 侧另有一份——两处的解析口径已经分叉（helper 不校验
                # `is_dir()`），同一条事实两个答案。判据见
                # tests/unit/skills/test_sandbox_root_single_source.py。
                from neurova.skills.sandbox_root import inject_sandbox_root

                params = inject_sandbox_root(self._agent, skill_name, params)
                # 执行 Skill——走 registry.execute_skill 正典 seam（生命周期
                # 事件/未注册 ValueError 语义由其统一承载，P1-#9 残留处理）
                result = await self._skill_registry.execute_skill(skill_name, params, context)
            # SkillResult dataclass → dict 归一（函数契约 Dict；下游
            # _result_is_success/展示层均按 dict 消费）
            if not isinstance(result, dict):
                result = {
                    "success": bool(getattr(result, "success", False)),
                    "output": getattr(result, "data", None) or getattr(result, "output", None),
                    "error": getattr(result, "error", None),
                }
            if _deps_warning and isinstance(result, dict):
                result.setdefault("deps_warning", _deps_warning)
            _p, _o = _prov(skill_name)
            record_turn_skill_funnel(
                _funnel_id,
                applied=True,
                ok=self._result_is_success(result),
                pool=_p,
                owner_key=_o,
            )
            return result

        except Exception as e:
            logger.error("Skill 执行失败: %s", e)
            _p, _o = _prov(skill_name)
            record_turn_skill_funnel(
                _funnel_id, applied=_funnel_applied, ok=False, pool=_p, owner_key=_o
            )
            return {"error": str(e)}
