# -*- coding: utf-8 -*-
"""PostChat 步骤状态与结果契约的唯一 owner。"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict


class StepStatus(str, Enum):
    """步骤执行状态"""

    PENDING = "pending"
    EXECUTED = "executed"
    SKIPPED = "skipped"
    FAILED = "failed"
    DEGRADED = "degraded"


@dataclass
class StepResult:
    """步骤执行结果"""

    step_name: str
    status: StepStatus
    message: str = ""
    duration_ms: float = 0.0
    data: Dict[str, Any] = field(default_factory=dict)
