# -*- coding: utf-8 -*-
"""技能运行时注册表与可执行技能（§4.4 单源收口）。

原 ``neurova/skill_system`` 包中的运行时能力（``SkillRegistry`` / 事件分发 /
``ToolSequenceSkill`` / 内置回退技能 / 全局单例工厂）整体并入 ``neurova.skills``：
- 领域模型唯一在 ``neurova.skills.models``（``Skill`` / ``SkillStatus`` / ``SkillResult``）；
- 事件唯一在 ``neurova.skills.events``（``SkillEvent``）；
- 本模块只保留运行时注册、执行、事件分发与内置工厂。
"""

from __future__ import annotations

import asyncio
import inspect
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Protocol, runtime_checkable

from neurova.core.lazy_singleton import lazySingleton
from neurova.core.logger import get_logger
from neurova.core.tool_trace import beginToolTrace, endToolTrace
from neurova.skills.events import SkillEvent
from neurova.skills.models import Skill, SkillResult, SkillSource, SkillStatus

logger = get_logger(__name__)


class ToolSequenceSkill(Skill):
    """把 manifest.config.tool_sequence 解释为可执行的多步技能。

    模式挖掘器（pattern_miner）、自然语言合成器（nl_synthesizer）、
    自动技能封装器（AutoSkillBuilder）产出的 manifest 都用相同的
    tool_sequence 形态。注册到 SkillRegistry 后，调用方即可实际执行
    序列内每一步（通过 tool_router），而不只是拿到一个空壳 Skill。

    占位符约定：步骤 params 中的 `{step_<idx>.<field>}` 会被替换为
    前置步骤执行结果的对应字段，方便步间变量传递。
    """

    def __init__(
        self,
        name: str,
        description: str,
        tool_sequence: list,
        tool_router: Any = None,
    ):
        super().__init__(name=name, description=description)
        self.config = {"tool_sequence": tool_sequence}
        self._tool_router = tool_router

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> SkillResult:
        sequence = (self.config or {}).get("tool_sequence") or []
        if not sequence:
            return SkillResult(success=False, error="技能 tool_sequence 为空")

        # P0-4：manifest 声明式权限——按自身声明裁决每一步（fail-closed）。
        # 无声明（存量技能）parse 为 None，维持旧行为，由治理预检兜底。
        from neurova.skills.permissions import check_tool_permission, parse_permissions

        _perm = parse_permissions((self.config or {}).get("permissions"))

        step_outputs: Dict[int, Any] = {}
        for idx, step in enumerate(sequence):
            # 步进归一化：进化产物（genetic_engine/skill_encapsulation/nl_synthesizer、
            # 冷启动恢复）的 tool_sequence 是 List[str]；create_skill 产物是
            # dict。str 步在此统一为 {"tool": str}，否则自动技能注册成功但
            # 调用必败（"第 0 步格式错误"），闭环后段全是假失败数据。
            if isinstance(step, str):
                step = {"tool": step, "params": {}}
            if not isinstance(step, dict):
                return SkillResult(
                    success=False,
                    error=f"第 {idx} 步格式错误：必须是 dict 或 str",
                )
            tool_name = step.get("tool")
            step_params = step.get("params") or {}
            if not tool_name:
                return SkillResult(success=False, error=f"第 {idx} 步缺少 tool 字段")

            # P0-4：步进裁决在路由之前——被拒步进不得真的执行工具
            if _perm is not None:
                _denial = check_tool_permission(_perm, tool_name)
                if _denial:
                    return SkillResult(
                        success=False,
                        error=f"第 {idx} 步工具被技能权限声明拒绝: {_denial}",
                    )

            if not self._tool_router:
                return SkillResult(
                    success=False,
                    error="自动技能执行需要 Agent 工具路由器（AgentSkill Manager未启用）",
                )
            rendered = self._render_params(step_params, step_outputs)
            try:
                _executor = getattr(self._tool_router, "tool_executor", None)
                if _executor is not None and hasattr(_executor, "execute"):
                    # 有 ToolExecutor 绑定时走完整执行咽喉（治理预检/审批/journal/
                    # 幂等/重试/hooks 全链），不再直落 ToolRouter._execute_builtin_tool。
                    from neurova.tool_layers.tool_result_contract import toolResultIsSuccess

                    result = await _executor.execute(tool_name, rendered)
                    if isinstance(result, dict):
                        ok = toolResultIsSuccess(result)
                        step_error = result.get("error")
                        step_output = result.get("result", result)
                    else:
                        ok = result is not None and bool(getattr(result, "success", False))
                        step_error = getattr(result, "error", None)
                        step_output = getattr(result, "result", None)
                else:
                    _rv = self._tool_router.execute(
                        tool_name=tool_name,
                        params=rendered,
                        agent_id=context.get("agent_id") if context else None,
                        user_id=context.get("user_id") if context else None,
                    )
                    result = await _rv if asyncio.iscoroutine(_rv) else _rv
                    ok = result is not None and bool(getattr(result, "success", False))
                    step_error = getattr(result, "error", None)
                    step_output = getattr(result, "result", None)
            except Exception as exc:  # noqa: BLE001 - 单步异常转诚实失败结果
                return SkillResult(
                    success=False,
                    error=f"第 {idx} 步工具 {tool_name} 异常: {exc}",
                )
            if not ok:
                return SkillResult(
                    success=False,
                    error=step_error or f"第 {idx} 步工具 {tool_name} 失败",
                )
            step_outputs[idx] = step_output
        return SkillResult(success=True, data=step_outputs)

    @staticmethod
    def _render_params(
        params: Dict[str, Any], step_outputs: Dict[int, Any]
    ) -> Dict[str, Any]:
        """把 `{step_<idx>.<field>}` 占位符替换为前序步骤输出。"""
        pattern = re.compile(r"\{step_(\d+)(?:\.([\w\.]+))?\}")

        def lookup(match):
            idx = int(match.group(1))
            path = match.group(2)
            value = step_outputs.get(idx)
            if value is None or not path:
                return ""
            for part in path.split("."):
                if isinstance(value, dict):
                    value = value.get(part)
                else:
                    value = getattr(value, part, None)
                if value is None:
                    return ""
            return str(value)

        rendered: Dict[str, Any] = {}
        for key, value in params.items():
            if isinstance(value, str):
                rendered[key] = pattern.sub(lookup, value)
            else:
                rendered[key] = value
        return rendered


class MemorySkill(Skill):
    """记忆 Skill（内置 executor 不可用时的回退实现）"""

    def __init__(self, memory_manager=None):
        super().__init__(name="memory", description="记忆管理 Skill")
        self.memory_manager = memory_manager

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> SkillResult:
        start_time = time.time()
        try:
            action = params.get("action", "search")
            if action == "search":
                query = params.get("query", "")
                results = await self._search_memory(query, params)
                return SkillResult(success=True, data=results, execution_time=time.time() - start_time)
            if action == "store":
                content = params.get("content", "")
                result = await self._store_memory(content, params)
                return SkillResult(success=True, data=result, execution_time=time.time() - start_time)
            return SkillResult(
                success=False,
                error=f"未知操作: {action}",
                execution_time=time.time() - start_time,
            )
        except Exception as e:  # noqa: BLE001 - 技能执行失败以结果返回
            return SkillResult(
                success=False,
                error=str(e),
                execution_time=time.time() - start_time,
            )

    async def _search_memory(self, query: str, params: Dict) -> List[Dict]:
        """搜索记忆（走注入的记忆管理器 recall）"""
        if self.memory_manager is None:
            return []
        limit = int(params.get("limit", 5) or 5)
        return self.memory_manager.recall(query, limit=limit)

    async def _store_memory(self, content: str, params: Dict) -> Dict:
        """存储记忆（走注入的记忆管理器 remember）"""
        if self.memory_manager is None:
            return {"stored": False, "error": "memory_manager 未注入"}
        memory_id = self.memory_manager.remember(content, auto_classify=False)
        return {"stored": True, "memory_id": memory_id}


class WebSearchSkill(Skill):
    """网络搜索 Skill（内置 executor 不可用时的回退实现）"""

    def __init__(self):
        super().__init__(name="web_search", description="网络搜索 Skill")

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> SkillResult:
        start_time = time.time()
        try:
            query = params.get("query", "")
            results = await self._search_web(query, params)
            return SkillResult(success=True, data=results, execution_time=time.time() - start_time)
        except Exception as e:  # noqa: BLE001 - 技能执行失败以结果返回
            return SkillResult(
                success=False,
                error=str(e),
                execution_time=time.time() - start_time,
            )

    async def _search_web(self, query: str, params: Dict) -> List[Dict]:
        """搜索网络（urllib 直接发起请求，与防 SSRF 的 executor 路径解耦）"""
        if not query:
            return []
        try:
            import urllib.parse
            import urllib.request

            url = f"https://www.google.com/search?q={urllib.parse.quote(query)}&hl=zh-CN"

            def fetchHtml() -> str:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.read().decode("utf-8", errors="replace")

            html = await asyncio.to_thread(fetchHtml)
            snippets = re.findall(r'<div[^>]*class="[^"]*"[^>]*>(.*?)</div>', html, re.DOTALL)
            text = re.sub(r"<[^>]+>", "", " ".join(snippets[:5]))
            text = re.sub(r"\s+", " ", text).strip()[:500]
            return [
                {
                    "query": query,
                    "snippet": text or f"搜索 '{query}' 完成，但未能提取摘要。",
                }
            ]
        except Exception as e:  # noqa: BLE001 - 失败交 execute 诚实返回
            raise RuntimeError(f"搜索失败: {e}") from e


class FileOperationSkill(Skill):
    """文件操作 Skill（内置 executor 不可用时的回退实现）"""

    def __init__(self):
        super().__init__(name="file_operation", description="文件操作 Skill")

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> SkillResult:
        start_time = time.time()
        try:
            operation = params.get("operation", "read")
            if operation == "read":
                result = await self._read_file(params.get("file_path", ""), params)
                return SkillResult(success=True, data=result, execution_time=time.time() - start_time)
            if operation == "write":
                result = await self._write_file(
                    params.get("file_path", ""), params.get("content", ""), params
                )
                return SkillResult(success=True, data=result, execution_time=time.time() - start_time)
            return SkillResult(
                success=False,
                error=f"未知操作: {operation}",
                execution_time=time.time() - start_time,
            )
        except Exception as e:  # noqa: BLE001 - 技能执行失败以结果返回
            return SkillResult(
                success=False,
                error=str(e),
                execution_time=time.time() - start_time,
            )

    async def _read_file(self, file_path: str, params: Dict) -> Dict:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return {"content": f.read(), "file_path": file_path}
        except Exception as e:  # noqa: BLE001 - 文件读取失败以错误字典返回
            return {"error": str(e)}

    async def _write_file(self, file_path: str, content: str, params: Dict) -> Dict:
        try:
            with open(file_path, "w", encoding="utf-8") as f:
                f.write(content)
            return {"success": True, "file_path": file_path}
        except Exception as e:  # noqa: BLE001 - 文件写入失败以错误字典返回
            return {"error": str(e)}


@runtime_checkable
class SkillRegistryProtocol(Protocol):
    """SkillRegistry 统一接口协议（唯一运行时实现）。

    Interface(seam):
        - skills: Dict[str, Skill] — 已注册 Skill 字典
        - get_skill(name) -> Skill | None — 定位单个 Skill 的唯一取键口
        - register(skill: Skill) -> None — 注册单个 Skill
        - register_skill(manifest, path=None) -> bool — manifest 兼容入口
        - list_skills() -> List[Skill] — 列出所有 Skill 信息快照
        - execute_skill(name, args, context=None) -> SkillResult — 异步执行 Skill
    """

    @property
    def skills(self) -> Dict[str, "Skill"]:
        """已注册的 Skill 字典快照。"""
        ...

    def get_skill(self, skill_name: str) -> Optional["Skill"]:
        """定位单个 Skill——name 与身份域两个形态都归一到同一个对象。"""
        ...

    def register(self, skill: "Skill") -> None:
        """注册单个 Skill。"""
        ...

    def register_skill(self, manifest: Any, path: Optional[Any] = None) -> bool:
        """兼容 API:接受 manifest 对象注册 Skill。"""
        ...

    def list_skills(self) -> List["Skill"]:
        """列出所有 Skill 信息。"""
        ...

    async def execute_skill(
        self, skill_name: str, params: Dict[str, Any], context: Optional[Dict] = None
    ) -> "SkillResult":
        """异步执行 Skill。"""
        ...


class SkillRegistry:
    """Skill 注册表"""

    def __init__(self):
        self._skills: Dict[str, Skill] = {}
        # 身份域索引：skill_id/id → 同一个 Skill 对象。
        # 主字典按 skill.name 建键（name 是执行与展示域：工具清单、LLM 调用都用它），
        # 而进化侧取键拿的是 resolve_skill_identity()（skill_id 优先）—— 两者在
        # id != name 时不是同一个串，统一在这里建档，避免消费方各写一套取键。
        self._identity_index: Dict[str, Skill] = {}
        self._event_handlers: List[Callable] = []
        self._event_callbacks: Dict[str, List[Callable]] = {}
        self._registration_lock = threading.RLock()
        # 同名覆盖计数（工单 006 的可观测读数，供运维复算存量库的冲突规模）
        self._name_collision_count = 0
        # 工具路由器注入: 恢复/注册 ToolSequenceSkill(自动技能)时需要
        # 执行体依靠此路由逐步骤执行工具; 未注入时合成技能"能看见不能调"
        self.tool_router: Any = None

    def set_tool_router(self, tool_router: Any) -> None:
        """绑定工具路由器（agent_core.init_tools 在创建 ToolRouter 后调用）"""
        self.tool_router = tool_router

    def register(self, skill: Skill):
        """注册 Skill（注册边界 canonicalize 身份 + 指纹去重 + 同名覆盖计数）。"""
        from neurova.skills.creation_governance import manifest_fingerprint
        from neurova.skills.skill_contract import canonicalize_skill_identity

        with self._registration_lock:
            key = manifest_fingerprint(
                {"config": getattr(skill, "config", {}),
                 "description": getattr(skill, "description", "")}
            )
            for existing in self._skills.values():
                if key and manifest_fingerprint(
                    {"config": getattr(existing, "config", {}),
                     "description": getattr(existing, "description", "")}
                ) == key:
                    return existing
            # canonicalize 已经算出最终身份，直接用它登记，不再二次解析
            identity = canonicalize_skill_identity(skill, fallback=getattr(skill, "name", "") or "")
            # 同名覆盖告警：注册表按 `skill.name` 建键，而身份是 `skill_id`——
            # `name ≠ skill_id` 的自动技能会静默顶掉先到的同名条目；此处只出声不硬拒
            # （存量库当场硬拒会让装配失败），计数可观测。
            self._warn_on_name_collision(skill)
            self._skills[skill.name] = skill
            if identity:
                self._identity_index[identity] = skill
            return skill

    def _warn_on_name_collision(self, skill: "Skill") -> None:
        """同名不同身份的覆盖出声（计数可观测，不硬拒）。"""
        existing = self._skills.get(skill.name)
        if existing is None or existing is skill:
            return
        from neurova.skills.skill_contract import resolve_skill_identity

        incoming = resolve_skill_identity(skill, fallback=getattr(skill, "name", ""))
        resident = resolve_skill_identity(existing, fallback=getattr(existing, "name", ""))
        if incoming and resident and incoming == resident:
            return
        self._name_collision_count = getattr(self, "_name_collision_count", 0) + 1
        logger.warning(
            "技能同名覆盖（name=%s）：%s 顶替 %s；注册表按 name 建键，两者身份不同则"
            "先到者在工具面上静默消失（累计 %d 次）",
            skill.name, incoming or "?", resident or "?", self._name_collision_count,
        )

    @property
    def skills(self) -> Dict[str, Skill]:
        """已注册的 Skill 字典快照（防迭代时被并发注册/注销改字典）。"""
        with self._registration_lock:
            return dict(self._skills)

    @staticmethod
    def _applyManifestFields(target: Skill, manifest: Any, config_dict: Dict[str, Any]) -> None:
        """把 manifest 身份/元数据复制到运行时 Skill（同一模型，不丢失字段）。"""
        target.id = str(getattr(manifest, "id", "") or getattr(manifest, "skill_id", "") or "")
        target.version = str(getattr(manifest, "version", "1.0.0") or "1.0.0")
        target.author = str(getattr(manifest, "author", "") or "")
        target.source = getattr(manifest, "source", SkillSource.LOCAL)
        target.enabled = bool(getattr(manifest, "enabled", True))
        target.metadata = getattr(manifest, "metadata", None)
        target.config = config_dict
        target.created_at = str(getattr(manifest, "created_at", "") or "")
        target.updated_at = str(getattr(manifest, "updated_at", "") or "")
        target.permissions = getattr(manifest, "permissions", None)
        target.status = getattr(manifest, "status", SkillStatus.ACTIVE)
        target.tags = list(getattr(manifest, "tags", []) or [])
        target.parameters = getattr(manifest, "parameters", {}) or {}
        target.required_params = list(getattr(manifest, "required_params", []) or [])
        target.category = str(getattr(manifest, "category", "general") or "general")
        target.usage_count = int(getattr(manifest, "usage_count", 0) or 0)
        target.success_rate = float(getattr(manifest, "success_rate", 0.0) or 0.0)

    def register_skill(self, manifest, path=None) -> bool:
        """接受 manifest + path 两参数注册 Skill（模型统一后的唯一 manifest 入口）。

        - 已是可执行子类（ExecutorBackedSkill / ToolSequenceSkill / 用户子类）：直接注册；
        - manifest 含 tool_sequence：构造 ToolSequenceSkill 并保留 manifest 全部字段；
        - 其余 manifest：构造运行时 Skill 对象（配置/权限/身份不丢失）。
        """
        try:
            if isinstance(manifest, Skill) and type(manifest) is not Skill:
                self.register(manifest)
                return True

            if isinstance(manifest, Skill):
                name = manifest.name or manifest.id or str(manifest)
                description = manifest.description or ""
            else:
                name = getattr(manifest, "name", None) or getattr(manifest, "id", None) or str(manifest)
                description = getattr(manifest, "description", "") or ""
            _config = getattr(manifest, "config", None)
            config_dict = dict(_config) if isinstance(_config, dict) else {}

            # P0-4：manifest 携带的权限声明并入 config（运行时按声明裁决）
            _perm_raw = getattr(manifest, "permissions", None)
            if _perm_raw is not None and "permissions" not in config_dict:
                _perm_dict = _perm_raw.to_dict() if hasattr(_perm_raw, "to_dict") else _perm_raw
                if isinstance(_perm_dict, dict):
                    config_dict = {**config_dict, "permissions": _perm_dict}

            # 自动技能：含 tool_sequence 时构造可执行子类
            if isinstance(config_dict.get("tool_sequence"), list) and config_dict["tool_sequence"]:
                tool_router = getattr(self, "tool_router", None)
                skill: Skill = ToolSequenceSkill(
                    name=name,
                    description=description,
                    tool_sequence=config_dict["tool_sequence"],
                    tool_router=tool_router,
                )
                self._applyManifestFields(skill, manifest, config_dict)
                self._carry_manifest_identity(skill, manifest)
                self.register(skill)
                return True

            skill = Skill(name=name, description=description)
            self._applyManifestFields(skill, manifest, config_dict)
            self._carry_manifest_identity(skill, manifest)
            self.register(skill)
            return True
        except Exception as exc:  # noqa: BLE001 - 兼容入口返回布尔，故障出声
            logger.warning("技能 manifest 注册失败（%s）: %s", manifest, exc)
            return False

    @staticmethod
    def _carry_manifest_identity(skill, manifest) -> None:
        """register_skill 兼容 API 边界：manifest 账本身份（id/skill_id）传给运行时对象。"""
        from neurova.skills.skill_contract import resolve_skill_identity

        ident = resolve_skill_identity(manifest)
        if not ident:
            return
        try:
            if not (getattr(skill, "skill_id", "") or "").strip():
                skill.skill_id = ident
        except Exception as exc:  # noqa: BLE001 - 只读对象降级，register() 仍按 name 归一
            logger.debug("技能 %s 身份字段写入失败，回退注册键名: %s", ident, exc)

    def _lookup(self, key: str) -> Optional[Skill]:
        """注册表唯一的取键口：name 与身份域都归一到同一个对象。"""
        with self._registration_lock:
            skill = self._skills.get(key)
            if skill is not None:
                return skill
            return self._identity_index.get(key)

    def set_skill_enabled(self, skill_name: str, enabled: bool) -> bool:
        """启用/禁用技能。Returns: True 表示状态已变更；技能不存在返回 False。"""
        with self._registration_lock:
            skill = self._lookup(skill_name)
            if skill is None:
                return False
            skill.status = SkillStatus.ACTIVE if enabled else SkillStatus.INACTIVE
            return True

    def unregister(self, skill_name: str):
        """注销 Skill（任一历史形态的键都要能注销干净）"""
        with self._registration_lock:
            skill = self._lookup(skill_name)
            if skill is None:
                return
            self._skills.pop(getattr(skill, "name", skill_name), None)
            for identity, target in list(self._identity_index.items()):
                if target is skill:
                    self._identity_index.pop(identity, None)

    def get_skill(self, skill_name: str) -> Optional[Skill]:
        """获取 Skill（name / skill_id 皆可）"""
        return self._lookup(skill_name)

    def has_skill(self, skill_name: str) -> bool:
        """检查 Skill 是否存在（与 get_skill 同一口径，不许两套判定）"""
        return self._lookup(skill_name) is not None

    def list_skills(self) -> List[Skill]:
        """列出所有 Skill 信息快照（返回统一 Skill 模型，不再有独立 SkillInfo 类）。"""
        with self._registration_lock:
            skills = list(self._skills.values())
        return [skill.get_info() for skill in skills]

    def get_skill_names(self) -> List[str]:
        """获取所有 Skill 名称"""
        with self._registration_lock:
            return list(self._skills.keys())

    def clear(self) -> None:
        """清空所有已注册技能（主要用于测试与重置）。"""
        with self._registration_lock:
            self._skills.clear()
            self._identity_index.clear()

    def _inactiveSkillResult(self, skill_name: str, skill: Skill) -> Optional[SkillResult]:
        status = getattr(skill, "status", None)
        if status is None:
            return None
        value = str(getattr(status, "value", status) or "").strip().lower()
        if value == SkillStatus.ACTIVE.value:
            return None
        return SkillResult(success=False, error=f"Skill {skill_name} is inactive")

    async def execute_skill(
        self, skill_name: str, params: Dict[str, Any], context: Optional[Dict] = None
    ) -> SkillResult:
        """执行 Skill"""
        skill = self.get_skill(skill_name)
        if not skill:
            return SkillResult(success=False, error=f"Skill {skill_name} 不存在")
        inactive = self._inactiveSkillResult(skill_name, skill)
        if inactive is not None:
            return inactive

        # 触发前置事件
        self._emit_event("before_execute", skill_name, params)

        trace_token, trace = beginToolTrace()
        try:
            result = await skill.execute(params, context)

            # 触发后置事件（带执行入参/上下文/工具 trace，供进化侧落证据）
            self._emit_event(
                "after_execute", skill_name, result, params=params, context=context,
                trace=trace,
            )

            return result
        except Exception as e:  # noqa: BLE001 - 执行异常转为失败结果并触发错误事件
            self._emit_event(
                "error", skill_name, {"error": str(e)}, params=params, context=context,
                trace=trace,
            )
            return SkillResult(success=False, error=str(e))
        finally:
            endToolTrace(trace_token)

    def add_event_handler(self, handler: Callable):
        """添加事件处理器"""
        self._event_handlers.append(handler)

    def register_event_callback(self, event_type: str, handler: Callable):
        """按事件类型注册回调。

        handler 收到 (skill, data) 两个参数（skill 为 None 表示未注册的 skill）。
        供 agent_core 按 SkillEvent.POST_EXECUTE 等事件类型注册回调。
        """
        self._event_callbacks.setdefault(event_type, []).append(handler)

    def _emit_event(
        self, event_type: str, skill_name: str, data: Any = None, **meta: Any
    ):
        """触发事件。

        `meta` 只发给声明了 **kwargs 的类型化回调，旧的 (skill, data) 两参
        回调保持原签名——带证据不能以破坏既有契约为代价。
        """
        event = SkillEvent(event_type, skill_name, data)
        for handler in self._event_handlers:
            try:
                handler(event)
            except Exception as e:  # noqa: BLE001 - 回调异常不得打断执行
                logger.error(f"事件处理失败: {e}")
        # 按事件类型分发给 register_event_callback 注册的回调（传 skill + data）
        skill = self._lookup(skill_name)
        for handler in self._event_callbacks.get(event_type, []):
            try:
                if meta and _accepts_event_meta(handler):
                    handler(skill, data, **meta)
                else:
                    handler(skill, data)
            except Exception as e:  # noqa: BLE001 - 回调异常不得打断执行
                logger.error(f"事件回调处理失败: {e}")


def _accepts_event_meta(handler: Callable) -> bool:
    """回调是否显式接收事件元数据（**kwargs）；签名不可读时按旧契约处理。"""
    try:
        parameters = inspect.signature(handler).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)


def create_default_skills(memory_manager=None) -> SkillRegistry:
    """创建默认 Skill 注册表。

    优先使用内置 executor（功能更完整，且文件操作带沙箱路径防护），通过
    ExecutorBackedSkill 桥接为异步 Skill；注册失败才回退到内置 Skill 子类。
    """
    registry = SkillRegistry()

    try:
        from neurova.skills.builtin import create_builtin_skills

        for skill in create_builtin_skills(memory_manager):
            registry.register(skill)
    except Exception as exc:  # noqa: BLE001 - 内置 executor 初始化失败时回退
        logger.warning("内置 executor 注册失败，回退到内置 Skill 子类: %s", exc)
        registry.register(MemorySkill(memory_manager))
        registry.register(WebSearchSkill())
        registry.register(FileOperationSkill())

    return registry


# ------------------------------------------------------------------
# 全局单例
# ------------------------------------------------------------------

_skill_registry_singleton = None


def registered_collision_count() -> int:
    """已创建的注册表上的同名覆盖累计次数（未创建时为 0）。

    观测面读数图标：**抓指标绝不懒建注册表**——没有注册表就是 0，不为读数造对象。
    """
    return int(getattr(_skill_registry_singleton, "_name_collision_count", 0) or 0)


@lazySingleton("_skill_registry_singleton")
def get_skill_registry(memory_manager=None) -> "SkillRegistry":
    """获取全局 SkillRegistry 单例（首次调用惰性创建，后续返回同一实例）。"""
    return create_default_skills(memory_manager)


__all__ = [
    "SkillRegistry",
    "SkillRegistryProtocol",
    "ToolSequenceSkill",
    "MemorySkill",
    "WebSearchSkill",
    "FileOperationSkill",
    "create_default_skills",
    "get_skill_registry",
    "registered_collision_count",
    "Skill",
    "SkillResult",
    "SkillStatus",
    "SkillEvent",
]
