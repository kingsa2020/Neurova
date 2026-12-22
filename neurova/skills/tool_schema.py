# -*- coding: utf-8 -*-
"""技能 → OpenAI function-call schema（§4.4 compat 退役后的唯一转换入口）。

原 ``neurova/skill_system/compat.py::OpenAISchemaAdapter`` 随旧包退役；
其 schema 生成职责收口为自由函数 ``skillToToolSchema``。模型已统一为
``neurova.skills.models.Skill``，不再存在需要解包的 tuple/class B 对象形态。
"""

from __future__ import annotations

from typing import Any, Dict, List

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def skillToToolSchema(skill: Any) -> Dict[str, Any]:
    """将 Skill 对象转换为 OpenAI function call schema。

    读取顺序：``skill._get_parameters()`` → 内置技能参数表
    ``get_builtin_skill_parameters(skill_name)`` → 空参数表。
    """
    skill_name = getattr(skill, "name", "unknown_skill")
    skill_desc = getattr(skill, "description", f"Skill: {skill_name}")

    props: Dict[str, Any] = {}
    required: List[str] = []

    params_info: Dict[str, Any] = {}
    getter = getattr(skill, "_get_parameters", None)
    if callable(getter):
        try:
            params_info = getter() or {}
        except Exception as e:  # noqa: BLE001 - schema 读取失败回退内置表
            logger.debug("skill %s._get_parameters() 失败: %s", skill_name, e)
            params_info = {}
    if not params_info:
        try:
            from neurova.skills.builtin.schemas import get_builtin_skill_parameters

            params_info = get_builtin_skill_parameters(skill_name)
        except ImportError as e:
            logger.debug("内置技能参数表不可用，%s 退化为空参 schema: %s", skill_name, e)
            params_info = {}

    for pname, pinfo in params_info.items():
        if not isinstance(pinfo, dict):
            continue
        props[pname] = {
            "type": pinfo.get("type", "string"),
            "description": pinfo.get("description", pname),
        }
        # B2：enum/default 必须透传到模型可见面
        if pinfo.get("enum"):
            props[pname]["enum"] = list(pinfo["enum"])
        if pinfo.get("default") is not None:
            props[pname]["default"] = pinfo["default"]
        if pinfo.get("required"):
            required.append(pname)

    return {
        "type": "function",
        "function": {
            "name": skill_name,
            "description": skill_desc,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
            },
        },
    }


__all__ = ["skillToToolSchema"]
