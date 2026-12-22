# -*- coding: utf-8 -*-
"""技能事件类型（§4.4 单源收口）。

原 ``skill_system.core.SkillEvent`` 已并入 ``neurova.skills.events``；
旧 ``neurova.skill_system`` 包整包退役，调用方统一写
``from neurova.skills.events import SkillEvent``。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict


class SkillEvent:
    """Skill 事件"""

    # 事件类型常量（与 SkillRegistry._emit_event 传入的字符串一致）
    PRE_EXECUTE = "before_execute"
    POST_EXECUTE = "after_execute"
    ERROR = "error"

    def __init__(self, event_type: str, skill_name: str, data: Any = None):
        self.event_type = event_type
        self.skill_name = skill_name
        self.data = data
        self.timestamp = datetime.now()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_type": self.event_type,
            "skill_name": self.skill_name,
            "data": self.data,
            "timestamp": self.timestamp.isoformat(),
        }


__all__ = ["SkillEvent"]
