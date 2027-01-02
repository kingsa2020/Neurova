# -*- coding: utf-8 -*-
"""输入节奏与动作速度档单源（AS-E7 / R3）。

封闭三档 `deliberate / balanced / fast`（默认 `balanced`），每档统一给出：
- `type_interval_seconds`：逐字符键入间隔（`computer_type` 像素兜底）；
- `key_interval_seconds`：组合键/重复键间隔（`computer_press_key`）；
- `drag_duration_seconds`：拖拽默认时长（`computer_drag`）；
- `pointer_move_seconds`：指针移动时长（光标速度：0=瞬时移动，>0=平滑移动耗时）。

`balanced` 与既有 AS-E 默认值逐项相等（0.01 / 0.05 / 0.25 / 0.0），
`DEFAULT_*` 常量由 `balanced` 档派生，保持旧导入与既有延迟基线不变。

配置单源：env `NEUROVA_CU_ACTION_SPEED` 显式优先 >
`app_settings.advanced.computer_action_speed` > `balanced`。
动作速度档只影响输入节奏与光标移动时长，不触碰模型/provider 路由。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "ACTION_SPEED_ENV",
    "ACTION_SPEED_SETTING",
    "ACTION_SPEEDS",
    "DEFAULT_ACTION_SPEED",
    "INPUT_PACING_BY_SPEED",
    "DEFAULT_TYPE_INTERVAL_SECONDS",
    "DEFAULT_DRAG_DURATION_SECONDS",
    "DEFAULT_KEY_INTERVAL_SECONDS",
    "DEFAULT_POINTER_MOVE_SECONDS",
    "MIN_DRAG_DURATION_SECONDS",
    "InputPacing",
    "pacingForSpeed",
    "resolveInputPacing",
    "inputSpeedSnapshot",
]

ACTION_SPEED_ENV = "NEUROVA_CU_ACTION_SPEED"
ACTION_SPEED_SETTING = "computer_action_speed"
ACTION_SPEEDS = ("deliberate", "balanced", "fast")
DEFAULT_ACTION_SPEED = "balanced"

INPUT_PACING_BY_SPEED: Dict[str, Dict[str, float]] = {
    "deliberate": {
        "type_interval_seconds": 0.06,
        "key_interval_seconds": 0.12,
        "drag_duration_seconds": 0.60,
        "pointer_move_seconds": 0.25,
    },
    "balanced": {
        "type_interval_seconds": 0.01,
        "key_interval_seconds": 0.05,
        "drag_duration_seconds": 0.25,
        "pointer_move_seconds": 0.0,
    },
    "fast": {
        "type_interval_seconds": 0.002,
        "key_interval_seconds": 0.01,
        "drag_duration_seconds": 0.10,
        "pointer_move_seconds": 0.0,
    },
}

_BALANCED_TIER = INPUT_PACING_BY_SPEED[DEFAULT_ACTION_SPEED]
DEFAULT_TYPE_INTERVAL_SECONDS = _BALANCED_TIER["type_interval_seconds"]
DEFAULT_DRAG_DURATION_SECONDS = _BALANCED_TIER["drag_duration_seconds"]
DEFAULT_KEY_INTERVAL_SECONDS = _BALANCED_TIER["key_interval_seconds"]
DEFAULT_POINTER_MOVE_SECONDS = _BALANCED_TIER["pointer_move_seconds"]
MIN_DRAG_DURATION_SECONDS = 0.05


@dataclass(frozen=True)
class InputPacing:
    """解析后的输入节奏（单档快照，供动作层/状态面消费）。"""

    speed: str
    source: str
    requested: str
    type_interval_seconds: float
    key_interval_seconds: float
    drag_duration_seconds: float
    pointer_move_seconds: float

    def asDict(self) -> Dict[str, Any]:
        return {
            "speed": self.speed,
            "source": self.source,
            "requested": self.requested,
            "type_interval_seconds": self.type_interval_seconds,
            "key_interval_seconds": self.key_interval_seconds,
            "drag_duration_seconds": self.drag_duration_seconds,
            "pointer_move_seconds": self.pointer_move_seconds,
        }


def _normalizeSpeed(raw: Any) -> str:
    return str(raw or "").strip().lower()


def _resolveSpeed() -> Tuple[str, str, str]:
    """(生效档, 来源, 原始请求值)。非法值回退 balanced 并在 source 如实标注。"""
    envRaw = _normalizeSpeed(os.environ.get(ACTION_SPEED_ENV))
    if envRaw:
        if envRaw in ACTION_SPEEDS:
            return envRaw, "env", envRaw
        return DEFAULT_ACTION_SPEED, "env_invalid", envRaw
    settingRaw = ""
    try:
        from neurova.core import app_settings as _appSettings

        advanced = _appSettings.get_advanced_settings() or {}
        settingRaw = _normalizeSpeed(advanced.get(ACTION_SPEED_SETTING))
    except Exception:  # noqa: BLE001 - 设置读取失败回默认（等价 balanced）
        return DEFAULT_ACTION_SPEED, "settings_error", ""
    if not settingRaw or settingRaw == DEFAULT_ACTION_SPEED:
        return DEFAULT_ACTION_SPEED, "default", ""
    if settingRaw in ACTION_SPEEDS:
        return settingRaw, "settings", settingRaw
    return DEFAULT_ACTION_SPEED, "settings_invalid", settingRaw


def pacingForSpeed(speed: Any) -> InputPacing:
    """按显式档名取节奏（封闭词表外抛 ValueError，不静默回落）。"""
    name = _normalizeSpeed(speed)
    if name not in INPUT_PACING_BY_SPEED:
        raise ValueError(f"动作速度档越界: {speed!r}（允许 {list(ACTION_SPEEDS)}）")
    return InputPacing(
        speed=name,
        source="explicit",
        requested=name,
        **INPUT_PACING_BY_SPEED[name],
    )


def resolveInputPacing() -> InputPacing:
    """解析当前生效输入节奏（env > app_settings advanced > balanced）。"""
    speed, source, requested = _resolveSpeed()
    return InputPacing(
        speed=speed,
        source=source,
        requested=requested,
        **INPUT_PACING_BY_SPEED[speed],
    )


def inputSpeedSnapshot() -> Dict[str, Any]:
    """只读状态面（`/v1/computer/status` 与 `computer_status` 同源，无密钥）。"""
    pacing = resolveInputPacing()
    return {
        "env": ACTION_SPEED_ENV,
        "setting": f"advanced.{ACTION_SPEED_SETTING}",
        "tiers": list(ACTION_SPEEDS),
        "default_speed": DEFAULT_ACTION_SPEED,
        "speed": pacing.speed,
        "source": pacing.source,
        "requested": pacing.requested,
        "pacing": {
            "type_interval_seconds": pacing.type_interval_seconds,
            "key_interval_seconds": pacing.key_interval_seconds,
            "drag_duration_seconds": pacing.drag_duration_seconds,
            "pointer_move_seconds": pacing.pointer_move_seconds,
        },
    }
