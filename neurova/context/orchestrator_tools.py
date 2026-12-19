"""ContextOrchestrator 工具面构建、门控与渲染深模块。"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

# Wave E 语义档向量缓存（按 agent 隔离的进程内注册表；SkillVectorCache 自带
# 磁盘持久化，这里只避免每轮重建对象）
_VECTOR_CACHES: dict = {}


class ContextToolsMixin:
    def _apply_tool_lifecycle(self, tools: Optional[List[Dict]]) -> Optional[List[Dict]]:
        """应用工具生命周期过滤（委托 EvolutionOrchestrator.on_before_tool_selection）

        根因修复: on_before_tool_selection 此前零生产调用——归档/冻结工具永远
        出现在 LLM 工具列表中。

        T-02：只取过滤语义。此前按权重重排整个 `tools` 数组，而权重每轮都在动
        （任一工具执行即改窗口成功率与惰性衰减），provider 前缀缓存要求目录会话
        内稳定——重排一次，整段目录及其后上下文全部重新计费。权重改作 catalog
        裁剪优先级（会话内冻结），下发顺序保持聚合顺序。
        """
        if not tools:
            return tools
        try:
            evolution = getattr(self._agent, "evolution", None)
            hook = getattr(evolution, "on_before_tool_selection", None)
            if not hook:
                return tools

            names = [t["function"]["name"] for t in tools if isinstance(t, dict) and t.get("function", {}).get("name")]
            result = hook(available_tools=names)
            if not isinstance(result, dict):
                return tools

            filtered = set(result.get("filtered", []) or [])
            # 裁剪优先级按会话冻结（钩子排序的唯一消费面＝目录压缩裁剪时谁先留下）。
            try:
                cache = getattr(self, "_toolClipOrder", None)
                if cache is None:
                    cache = self._toolClipOrder = {}
                ranking = [n for n in (result.get("ranking") or []) if n not in filtered]
                key = self._resolve_window_cache_key()
                if ranking and key not in cache:
                    cache[key] = ranking
                    while len(cache) > self._WINDOW_CACHE_SLOTS:
                        cache.pop(next(iter(cache)))
            except Exception as e:  # noqa: BLE001 - 簿记失败不改过滤语义
                logger.debug("工具裁剪优先级簿记跳过: %s", e)
            return [t for t in tools if (t.get("function") or {}).get("name") not in filtered]
        except Exception as e:
            logger.debug("工具生命周期过滤跳过: %s", e)
            return tools

    @staticmethod
    def _browserCapabilitySection(tools: List[Dict]) -> str:
        """浏览器/电脑工具在工具面出现时，追加真后端的能力描述段。

        能力描述以 BrowserManager.availableBackendNames() 的运行时实装为准，
        不把配置声明当成可用能力；没有已知后端时返回空串。
        """
        names = {
            str((tool.get("function") or {}).get("name") or "")
            for tool in tools
            if isinstance(tool, dict)
        }
        if not any(name.startswith(("browser_", "computer_")) for name in names):
            return ""
        try:
            from neurova.tool_layers.browser_capability import buildBrowserCapabilityContext

            return buildBrowserCapabilityContext()
        except Exception as exc:  # noqa: BLE001 - 能力段失败不阻断工具清单
            logger.debug("浏览器能力段注入失败（跳过）: %s", exc)
            return ""

    async def _apply_visibility_gate(self, tools: Optional[List[Dict]]) -> Optional[List[Dict]]:
        """A2 可见性门控（env 门控，默认关）：DEGRADED 工具从 LLM 工具面隐藏。

        与 _apply_tool_lifecycle（排序+archived/frozen 过滤）串联：
        build_tools_for_llm → _apply_tool_lifecycle → _apply_visibility_gate。
        默认零行为变化；NEUROVA_HIDE_DEGRADED_TOOLS=1 时隐藏（不删除——
        生命周期状态可恢复，恢复后自动重新可见）。
        """
        import os

        if not tools or os.environ.get("NEUROVA_HIDE_DEGRADED_TOOLS") != "1":
            return tools
        try:
            evolution = getattr(self._agent, "evolution", None)
            lifecycle = getattr(evolution, "tool_lifecycle", None)
            get_state = getattr(lifecycle, "get_state", None)
            if not callable(get_state):
                return tools
            kept = []
            for t in tools:
                name = t.get("function", {}).get("name", "")
                try:
                    state = get_state(name)
                    state_value = getattr(state, "value", None) or str(state or "")
                except Exception:
                    state_value = "active"
                if state_value == "degraded":
                    continue
                kept.append(t)
            if len(kept) != len(tools):
                logger.info("可见性门控: 隐藏 %s 个 DEGRADED 工具", len(tools) - len(kept))
            return kept if kept else tools
        except Exception as e:
            logger.debug("可见性门控跳过: %s", e)
            return tools

    def _apply_member_allowlist(self, tools):
        """M11（修复计划 2026-11-21）：成员（子代理）回合的**声明面**按派生
        白名单收窄——与执行咽喉（ToolExecutor._execute_single_tool 成员门）同一
        份白名单（spawn 时冻结进 run.tool_allowlist、_run_member 绑定 ContextVar）。
        原实现只在执行期结构化拒绝：子代理的 tools 参数仍列出主代理专属工具，
        浪费 token 且诱导模型反复撞门。白名单未绑定（顶层主 Agent）不收窄。"""
        try:
            from neurova.core.turn_context import get_subagent_tool_allowlist

            allowlist = get_subagent_tool_allowlist()
        except Exception:  # noqa: BLE001 - 上下文不可读按未收窄处理（执行门仍兜底）
            return tools
        if not allowlist or not tools:
            return tools
        kept = [
            t for t in tools
            if t.get("function", {}).get("name", "") in allowlist
        ]
        if len(kept) != len(tools):
            logger.info("成员声明面收窄: 按派生白名单隐藏 %s 个工具", len(tools) - len(kept))
        return kept if kept else tools

    def _apply_computer_mode_gate(self, tools):
        """A2 电脑操控模式门控：薄委托 `computer_use.mode_exposure`；非 fast eligible 时
        移除 `computer_fast`，慢模工具一项不动。"""
        from neurova.computer_use.mode_exposure import applyComputerModeGate

        return applyComputerModeGate(tools, agent=getattr(self, "_agent", None))

    def _apply_tool_search_compaction(self, tools):
        """A6 Tool Search（P2）：env 门控 + 规模阈值触发目录压缩。

        NEUROVA_TOOL_SEARCH=1 且（隐藏候选数 >= NEUROVA_TOOL_SEARCH_MIN_CATALOG，
        默认 40）时激活：直连工具（NEUROVA_TOOL_SEARCH_DIRECT 逗号清单，含默认
        核心集）+ 三个控制工具保持模型可见，其余参数 schema 移出 prompt；能力
        目录（name+description，18000 字符预算）注入清单尾部供 tool_search 检索。
        """
        import os as _os

        # P1-5：默认激活——隐藏候选达阈值
        # 即压缩；Wave E 收口 SettingPage：env 显式值 > tool_search_enabled
        # （app_settings，默认 True）> True
        from neurova.context.tool_search import tool_search_enabled as _ts_on

        if not tools or not _ts_on():
            return tools
        try:
            from neurova.context.tool_search import (
                apply_tool_search_compaction as _compact,
                render_directory,
            )

            direct = [
                n.strip()
                for n in _os.environ.get(
                    "NEUROVA_TOOL_SEARCH_DIRECT",
                    "memory_search,voice_memory_search,web_search,file_read,file_write,"
                    "file_edit,computer_shell,run_code,spawn_subagent,planning",
                ).split(",")
                if n.strip()
            ]
            # 2026-12-15 工作流发现性根修：意图回合把画布/定时工具提升为直连。
            # 根因与清单单源见 neurova/context/product_capability.py：普通聊天
            # 只看到 10 个直连工具，canvas_* 藏在 20k 目录的边缘，模型遇到
            # 「设计一个工作流」时不会主动检索，产出独立 Python 而不走画布。
            try:
                from neurova.computer_use.mode_exposure import modeDirectTools

                for name in modeDirectTools(agent=getattr(self, "_agent", None)):
                    if name not in direct:
                        direct.append(name)
            except Exception as e:  # noqa: BLE001 - 快模直连扩展失败回退旧工具面
                logger.debug("快模直连扩展跳过: %s", e)
            try:
                from neurova.context.product_capability import (
                    detectWorkflowIntent,
                    workflowCanvasDirectTools,
                )
                from neurova.core.turn_context import get_turn_user_input

                if detectWorkflowIntent(get_turn_user_input()):
                    for name in workflowCanvasDirectTools():
                        if name not in direct:
                            direct.append(name)
            except Exception as e:  # noqa: BLE001 - 扩展失败只回退旧工具面，不阻断压缩
                logger.warning("工作流意图工具面扩展跳过: %s", e)
            try:
                min_catalog = int(_os.environ.get("NEUROVA_TOOL_SEARCH_MIN_CATALOG", "40"))
            except ValueError:
                min_catalog = 40

            compacted = _compact(tools, direct, min_catalog=min_catalog)
            if compacted is None:
                return tools

            from neurova.context.tool_search import get_active_catalog, get_directory_budget

            catalog_entries = [e for e in get_active_catalog()]
            # T-02：目录超预算时按（会话冻结的）裁剪优先级淘汰；sort 稳定。
            _order = (getattr(self, "_toolClipOrder", None) or {}).get(self._resolve_window_cache_key(), [])
            if _order:
                _rank = {n: i for i, n in enumerate(_order)}
                catalog_entries.sort(key=lambda e: _rank.get(e["name"], len(_rank)))
            directory = render_directory(catalog_entries, max_chars=get_directory_budget())
            _nl = chr(10)
            directory_block = (
                _nl + _nl + "## 隐藏工具目录（schema 未加载）" + _nl
                + "以下工具可用 tool_search 检索、tool_describe 取参数 schema、tool_call 调用："
                + _nl + directory + _nl
            )
            # 目录以一个伪 schema 条目挂进 tools 参数（description 承载目录文本，
            # 不产生可执行入口——真调用走 tool_call）
            compacted.append(
                {
                    "type": "function",
                    "function": {
                        "name": "tool_search_directory",
                        "description": f"Hidden tool catalog. {directory_block}",
                        "parameters": {"type": "object", "properties": {}, "required": []},
                    },
                }
            )
            return compacted
        except Exception as e:
            logger.warning("Tool Search 压缩跳过: %s", e)
            return tools


def get_tool_call_format_hint() -> str:
    """文本模式专用的调用格式教学（provider 不支持原生 function calling 时的降级通道）。

    只允许出现在降级后的请求里；原生 FC 请求注入本提示会与 tools 参数
    形成双通道指令冲突，诱导模型放弃 tool_calls 机制。
    """
    return (
        "\n\n## 工具调用方式\n"
        "当前接口不支持函数调用，请用文本格式发起工具调用：\n"
        "`[TOOL_CALL:工具名(参数=值, ...)]`\n"
        "示例：`[TOOL_CALL:web_search(query=\"今日新闻\")]`\n"
    )


def render_tools_description(tools: List[Dict], max_chars: Optional[int] = None) -> str:
    """渲染工具清单 markdown（A4 预算降级，模块级纯函数便于测试）。

    预算默认 18000 字符（env NEUROVA_TOOL_PROMPT_BUDGET_CHARS 可覆盖），
    对齐 OC directory 模式量级。超预算降级序：
    1. 丢参数段（保留 name+完整 description）
    2. 截断 description（400→160→80 字符）
    3. 极限预算仍保留全部工具名条目（不删条目，防工具"消失"）
    """
    import os as _os

    if max_chars is None:
        try:
            max_chars = int(_os.environ.get("NEUROVA_TOOL_PROMPT_BUDGET_CHARS", "18000"))
        except ValueError:
            max_chars = 18000

    header = (
        "\n\n## 可用工具\n"
        "⚠️ **工具使用策略**：\n"
        "- 你具备真实工具能力。需要实时信息、文件读写、屏幕/浏览器操作等能力时，"
        "必须主动调用对应工具完成，不要回复\"我做不到/无法获取\"\n"
        "- 调用前确认参数完整；调用失败时阅读错误信息，修正参数重试或改用其他工具\n"
        "- 简单闲聊无需调用工具\n"
        "- `memory_search` 和 `voice_memory_search` 仅检索本 Agent 自身的历史记忆，"
        "不能搜互联网；实时信息请用 `weather` / `web_search`\n"
        "- `computer_shell` 可执行本地命令，注意安全性和权限\n"
    )

    def _line(t, with_params=True, desc_limit=None):
        fn = t["function"]
        desc = fn.get("description", "") or ""
        if desc_limit is not None and len(desc) > desc_limit:
            desc = desc[:desc_limit] + "…"
        params_desc = ""
        if with_params:
            params = fn.get("parameters", {}).get("properties", {})
            required = fn.get("parameters", {}).get("required", [])
            if params:
                param_list = [f"{k}{'(必填)' if k in required else ''}" for k in params]
                params_desc = f" — 参数: {', '.join(param_list)}"
        return f"- **{fn['name']}**: {desc}{params_desc}"

    def _join(lines):
        return "\n".join([header] + lines)

    # A6 闭环审计修复：目录伪条目只在 tools 参数承载（description 即目录文本），
    # markdown 渲染跳过——否则目录双份注入，且预算截断会毁掉目录显示
    budget_tools = [t for t in tools if t.get("function", {}).get("name") != "tool_search_directory"]
    if not budget_tools:
        budget_tools = tools

    lines = [_line(t) for t in budget_tools]
    if len(_join(lines)) <= max_chars:
        return _join(lines)

    # 降级 1：丢参数段
    lines = [_line(t, with_params=False) for t in budget_tools]
    if len(_join(lines)) <= max_chars:
        return _join(lines)

    # 降级 2：截断 description
    for limit in (400, 160, 80, 40):
        lines = [_line(t, with_params=False, desc_limit=limit) for t in budget_tools]
        if len(_join(lines)) <= max_chars:
            return _join(lines)

    # 极限：硬截断整体，保证所有工具名可见（附截断说明）
    text = _join(lines)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n⚠️ 工具清单过长已截断（{len(tools)} 个工具，预算 {max_chars} 字符）"
    return text


async def _build_tools_for_llm(self) -> Optional[List[Dict]]:
    """聚合所有工具为 OpenAI function call schema（内置 + Skill + MCP + 插件）"""
    from neurova.builtin_tools import get_builtin_tool_params

    tools = []
    user_id = getattr(self.config, "user_id", "default")
    logger.info(
        f"[TOOLS] 开始聚合工具, user_id={user_id}, has_tool_router={self.tool_router is not None}, has_skill_registry={self.skill_registry is not None}"
    )

    # 1. ToolRouter 聚合所有工具（含 MCP）
    if self.tool_router:
        try:
            all_tools = self.tool_router.get_all_tools(
                agent_id=self.config.agent_id,
                user_id=user_id,
            )
            tool_list = list(all_tools.values()) if isinstance(all_tools, dict) else list(all_tools)
            logger.info("[TOOLS] ToolRouter 返回 %s 个工具: %s", len(tool_list), [getattr(t, "name", str(t)) for t in tool_list])
            for t in tool_list:
                # tool_router 可能返回三种形态：已序列化的 OpenAI schema dict、
                # 普通 dict 工具、或带 to_openai_format 的对象，需兼容处理。
                if isinstance(t, dict) and isinstance(t.get("function"), dict) and t["function"].get("name"):
                    # 已是 OpenAI function call schema，直接采用（避免二次包装/误覆盖）
                    tools.append(t)
                    continue
                if isinstance(t, dict):
                    tool_name = t.get("name", "") or ""
                    tool_desc = t.get("description", "") or f"工具: {tool_name}"
                    builtin_params = get_builtin_tool_params(tool_name)
                elif hasattr(t, "to_openai_format"):
                    tools.append(t.to_openai_format())
                    continue
                else:
                    tool_name = getattr(t, "name", "") or ""
                    tool_desc = getattr(t, "description", "") or f"工具: {tool_name}"
                    builtin_params = get_builtin_tool_params(tool_name)
                builtin_params = builtin_params or {}
                tools.append(
                    {
                        "type": "function",
                        "function": {
                            "name": tool_name,
                            "description": tool_desc or builtin_params.get("description", f"工具: {tool_name}"),
                            "parameters": builtin_params.get(
                                "parameters", {"type": "object", "properties": {}, "required": []}
                            ),
                        },
                    }
                )
        except Exception:
            logger.exception("从 ToolRouter 获取工具列表失败")

    # 2. Skill Registry 工具 — 用实际参数 schema 替换 ToolRouter 的占位符
    # P2-4 cold 臂：turn 级 skills_off 上下文置真时本段整体缺席（与目录段同源，
    # 评测双臂之间唯一变量=技能库可见性）
    _skills_off = False
    try:
        from neurova.core.turn_context import get_turn_skills_off as _gso

        _skills_off = bool(_gso())
    except Exception:  # noqa: BLE001
        pass
    if self.skill_registry and not _skills_off:
        try:
            from neurova.skill_system.compat import unpack_skill  # H2 fix: 解包 class B 的 tuple

            # P2-5 paths 条件激活 + P2-2 阶梯预算 + Wave E 召回闭环：
            # 质量熔断（恒启用，预算开关与否都生效——它是安全闸不是优化）与
            # 语义档（bge ONNX，引擎缺失/失败优雅降级纯关键词）。
            from neurova.skills.skill_injection import match_skill_paths

            _turn_input = ""
            try:
                from neurova.core.turn_context import get_turn_user_input

                _turn_input = get_turn_user_input() or ""
            except Exception:  # noqa: BLE001 - 非轮次上下文（评测/脚本）按空输入
                pass
            _agent_id = str(getattr(self.config, "agent_id", "") or "default")

            # 质量读数（SkillService manifest 漏斗，无数据=不参熔断）
            _quality_lookup = None
            try:
                from neurova.skills.library_service import agentLibrary
                from neurova.skills.skill_injection import QualityInfo as _QI

                _qmap = {}
                # B6：经 library_service 唯一缓存单例取库，不再每轮新建 SkillService 读盘
                for _sid, _info in agentLibrary(_agent_id).iter_skills():
                    _u = _info.get("usage") or {}
                    _app = int(_u.get("applications", 0) or 0)
                    if _app > 0:
                        _qmap[_sid] = _QI(
                            applications=_app,
                            completions=int(_u.get("completions", 0) or 0),
                            fallbacks=int(_u.get("fallbacks", 0) or 0),
                        )
                if _qmap:
                    _quality_lookup = _qmap.get
            except Exception:  # noqa: BLE001 - 质量面故障不影响注入
                pass

            # Wave H-W2：轮级可见视图在场时——质量读数改取视图（三库各自的
            # 账：agent 副本记 agent 账、user 副本记 user 账、public 为聚合
            # 账），并以视图白名单过滤 registry（视图外执行体不进 schema；
            # 内置技能已由 build_turn_view 的 registry 底座并入白名单）。
            _view = None
            try:
                from neurova.core.turn_context import get_turn_skill_view

                _view = get_turn_skill_view()
            except Exception:  # noqa: BLE001
                _view = None
            if _view is not None:
                _quality_lookup = _view.quality_for

            _items = [
                (n, unpack_skill(raw))
                for n, raw in self.skill_registry.skills.items()
            ]
            if _view is not None:
                _items = [(n, s) for n, s in _items if _view.invocable(n)]
            # 质量熔断先行（quality_blocked 单源判据）
            if _quality_lookup is not None:
                from neurova.skills.skill_injection import quality_blocked as _qb

                _items = [(n, s) for n, s in _items if not _qb(_quality_lookup(n))]

            # 语义档（三态：agent 显式配置 > env/设置中心 skill_semantic_recall_enabled，
            # 判定单源在 skill_semantics.semantic_recall_enabled）
            _semantic: dict = {}
            _sem_cfg = getattr(self.config, "skill_semantic_recall_enabled", None)
            if _sem_cfg is None:
                try:
                    from neurova.skills.skill_semantics import semantic_recall_enabled

                    _sem_on = semantic_recall_enabled()
                except Exception:  # noqa: BLE001
                    _sem_on = True
            else:
                _sem_on = bool(_sem_cfg)
            if _sem_on and _turn_input and _items:
                try:
                    from pathlib import Path as _P

                    from neurova.core.agent_workspaces import get_agent_skills_dir
                    from neurova.skills.skill_semantics import (
                        SkillVectorCache,
                        semantic_scores_for,
                    )

                    _cache = _VECTOR_CACHES.get(_agent_id)
                    if _cache is None:
                        _cache = SkillVectorCache(
                            cache_file=_P(get_agent_skills_dir(str(_agent_id)) / "embeddings.json")
                        )
                        _VECTOR_CACHES[_agent_id] = _cache
                    _semantic = semantic_scores_for(_cache, _turn_input, dict(_items))
                except Exception:  # noqa: BLE001 - 语义档故障回退关键词档
                    _semantic = {}

            # 开关解析内联（不新增 self 方法依赖，兼容既有 spec=[] 替身契约）：
            # agent 显式配置（非 None）> app_settings advanced 段（默认开）
            _budget_cfg = getattr(self.config, "skill_schema_budget_enabled", None)
            if _budget_cfg is None:
                try:
                    from neurova.core.app_settings import get_advanced_settings

                    _budget_on = bool(get_advanced_settings().get("skill_schema_budget_enabled", True))
                except Exception:  # noqa: BLE001 - 设置故障保持功能开
                    _budget_on = True
            else:
                _budget_on = bool(_budget_cfg)
            if _budget_on:
                from neurova.skills.skill_injection import select_skills_for_turn

                _picked = set(
                    select_skills_for_turn(
                        dict(_items),
                        _turn_input,
                        max_skills=int(getattr(self.config, "skill_schema_max", 20) or 20),
                        semantic_scores=_semantic or None,
                    )
                )
                _items = [(n, s) for n, s in _items if n in _picked]

            for skill_name, skill in _items:
                # P2-5：paths 门（未设定恒通过；显式 $mention 路径不经此处，
                # 用户意志优先于条件激活）
                if not match_skill_paths(skill, _turn_input):
                    continue
                # B2（工具面审计）：config.model_invocable=False 的技能不进模型工具面
                # （人肉/API 仍可调用——SkillRegistry 与执行路径不受影响）
                if isinstance(getattr(skill, "config", None), dict) and skill.config.get("model_invocable") is False:
                    continue
                # 尝试用 OpenAI Schema Adapter 生成带参数的 schema
                try:
                    from neurova.skill_system.compat import OpenAISchemaAdapter

                    schema = OpenAISchemaAdapter.skill_to_tool_schema(skill)
                except ImportError:
                    # Fallback：用 _get_parameters() 构建
                    params_info = skill._get_parameters() if hasattr(skill, "_get_parameters") else {}
                    props = {}
                    required = []
                    for pname, pinfo in params_info.items():
                        props[pname] = {"type": pinfo.get("type", "string"), "description": pname}
                        if pinfo.get("required"):
                            required.append(pname)
                    schema = {
                        "type": "function",
                        "function": {
                            "name": skill.name,
                            "description": skill.description,
                            "parameters": {"type": "object", "properties": props, "required": required},
                        },
                    }
                # 同名合并以"参数定义更完整者"为准：
                # 历史上无条件用技能 schema 覆盖，导致 web_search 等内置工具
                # 的完整参数被空参 proxy 抹掉（模型看不到怎么传参）
                existing_idx = next((i for i, t in enumerate(tools) if t["function"]["name"] == skill_name), -1)
                if existing_idx >= 0:
                    existing = tools[existing_idx]
                    new_props = (schema.get("function", {}).get("parameters", {}) or {}).get("properties", {}) or {}
                    old_props = (existing.get("function", {}).get("parameters", {}) or {}).get("properties", {}) or {}
                    tools[existing_idx] = schema if len(new_props) > len(old_props) else existing
                else:
                    tools.append(schema)
        except Exception:
            logger.exception("从 SkillRegistry 获取工具失败")

    # 3.5 workflow_as_tool（P1-3）：已发布工作流注册为 agent 工具
    # （DAG start 节点 fields 天然自带输入校验；失败静默跳过——可选增强）
    try:
        from neurova.api.endpoints.neurflow_api import _get_storage
        from neurova.collaboration.neurflow.workflow_as_tool import list_published_workflows_as_tools

        wf_tools = list_published_workflows_as_tools(_get_storage())
        existing_names = {t["function"]["name"] for t in tools}
        for wt in wf_tools:
            if wt["name"] not in existing_names:
                tools.append({
                    "type": "function",
                    "function": {
                        "name": wt["name"],
                        "description": wt["description"],
                        "parameters": wt["parameters"],
                    },
                })
    except Exception as e:
        logger.debug("workflow_as_tool 工具注入失败（跳过）: %s", e)

    # 过滤掉格式不正确的工具（某些 provider 要求 tools 中每个元素都必须有 function 字段）
    valid_tools = []
    for t in tools:
        if isinstance(t, dict) and "function" in t and isinstance(t["function"], dict) and "name" in t["function"]:
            valid_tools.append(t)
        else:
            logger.warning("跳过格式不正确的工具: %s", t)
    tools = valid_tools

    # Schema 消毒：provider（尤其国产 OpenAI 兼容端）对 parameters 校验严格，
    # 缺 type/properties 常触发 400 → 触发降级路径整轮丢失工具
    for t in tools:
        params = t["function"].setdefault("parameters", {})
        if not isinstance(params, dict):
            params = {}
            t["function"]["parameters"] = params
        params.setdefault("type", "object")
        props = params.setdefault("properties", {})
        if not isinstance(props, dict):
            params["properties"] = {}

    if tools:
        logger.info("🔧 为 LLM 提供 %s 个工具: %s", len(tools), [t['function']['name'] for t in tools])
    return tools if tools else None
