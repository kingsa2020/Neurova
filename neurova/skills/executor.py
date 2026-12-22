# -*- coding: utf-8 -*-
"""SkillExecutor - 技能执行器基类与桥接（§4.4 单源收口）。

- 领域模型唯一在 ``neurova.skills.models``（``Skill`` / ``SkillResult``）；
- 同步 executor 经 ``ExecutorBackedSkill`` 桥接为可被 ``SkillRegistry.execute_skill()`` 调用的异步 Skill；
- 执行层 ``output`` 与运行层 ``data`` 是同一存储字段的别名，不再有两份结果类。
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger
from neurova.skills.models import Skill, SkillResult

logger = get_logger(__name__)

__all__ = [
    "BaseSkillExecutor",
    "ExecutorBackedSkill",
    "SkillExecutor",
    "SkillResult",
]


class SkillExecutor(ABC):
    """技能执行器抽象基类。

    子类必须实现 execute() 方法；属性 skill_id / skill_name 由 BaseSkillExecutor 提供。
    """

    @abstractmethod
    def execute(self, *args, **kwargs) -> SkillResult:
        """执行技能并返回 SkillResult。"""
        ...


class BaseSkillExecutor(SkillExecutor):
    """技能执行器基类（提供通用 __init__ 和 __repr__）"""

    def __init__(self, skill_id: str, skill_name: str = ""):
        self.skill_id = skill_id
        self.skill_name = skill_name or skill_id

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(skill_id={self.skill_id!r}, skill_name={self.skill_name!r})"


class ExecutorBackedSkill(Skill):
    """将同步 BaseSkillExecutor 桥接为可被 SkillRegistry 调用的异步 Skill。

    - 继承唯一 Skill 模型，注册表 ``isinstance(manifest, Skill)`` 契约统一；
    - execute() 在线程池中运行同步 executor，避免阻塞事件循环；
    - 返回统一 ``SkillResult``（executor 层 output 字段已并入 data，无需形状转换）。
    """

    def __init__(self, executor: "BaseSkillExecutor"):
        super().__init__(name=executor.skill_id, description=executor.skill_name)
        self.skill_id = executor.skill_id
        self._executor = executor

    def _get_parameters(self) -> Dict[str, Any]:
        """获取该技能的工具参数 Schema（OpenAI function calling 格式）。"""
        try:
            from neurova.skills.builtin.schemas import get_builtin_skill_parameters

            return get_builtin_skill_parameters(self.name)
        except Exception as e:  # noqa: BLE001 - 读取失败如实告警并退回空参
            logger.warning("技能 %s 参数 schema 解析失败，退化为空参: %s", self.name, e)
            return {}

    async def execute(
        self, params: Dict[str, Any], context: Optional[Dict] = None
    ) -> SkillResult:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, self._executor.execute, params)
        if result is None:
            return SkillResult(success=False, error="executor 返回空结果")
        if isinstance(result, SkillResult):
            return result
        return SkillResult(
            success=bool(getattr(result, "success", False)),
            data=getattr(result, "output", getattr(result, "data", None)),
            error=getattr(result, "error", None),
            metadata=getattr(result, "metadata", None) or {},
            execution_time=float(getattr(result, "execution_time", 0.0) or 0.0),
        )
