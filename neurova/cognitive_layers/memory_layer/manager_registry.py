"""MemoryManager 按作用域复用的实例注册表。"""
from __future__ import annotations

import sys
import threading
from typing import Dict, Optional, Tuple, TYPE_CHECKING

from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol

if TYPE_CHECKING:
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

_default_manager: Optional["MemoryManager"] = None
_managers: Dict[Tuple[str, str, str, str], "MemoryManager"] = {}
_manager_lock = threading.RLock()


def _default_db_path_for(agent_id: str) -> str:
    """agent 标准记忆库路径（与 AgentConfig 一致：<agent_root>/memory/memory.db）。

    原默认值 "neurova_memory.db" 是相对路径——持久化文件随进程 cwd 散落
    （项目根 / data / neurova/memory/data 各一份且互不一致）。
    """
    from neurova.core.agent_workspaces import get_agent_memory_db_path

    path = get_agent_memory_db_path(agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    return str(path)


def get_memory_manager(
    agent_id: str = "default",
    user_id: str = "default",
    db_path: str = "",
    neuser_id: str = "default",
) -> MemoryManager:
    """按作用域获取/创建 MemoryManager（同作用域复用实例）。

    根因修复 (2026-09-02)：
    1. 原实现是进程级单例——首个调用者的 agent/db_path/scope 定终身，后续
       agent/用户参数全部被忽略；API 统计由此永远读不到 Agent 实例写入
       agent_workspaces 的真实记忆（Dashboard 记忆恒 0）。
    2. 原默认 db_path 为相对路径，持久化文件随 cwd 散落；现按 agent 工作区
       标准路径解析（与 AgentConfig 同源）。
    3. user_id 兼容端点传入的身份字典（get_current_user 结果），按
       user_id/neuser_id 提取，杜绝 dict 冒充 user_id 破坏三层隔离。
    """
    global _default_manager
    from neurova.cognitive_layers.memory_layer.manager import MemoryManager

    if isinstance(user_id, dict):
        neuser_id = user_id.get("neuser_id") or neuser_id
        user_id = user_id.get("user_id") or user_id.get("id") or "default"
    if not db_path and user_id == "default" and neuser_id == "default":
        # 运行时已有该 Agent 时复用其 MemoryManager 同一实例（避免同库双实例、
        # 两套缓存各自写）；无运行时/离线场景才落到下方作用域工厂。
        try:
            from neurova.api.endpoints import get_agent_instance

            runtimeAgent = get_agent_instance(str(agent_id or ""))
            runtimeManager = getattr(runtimeAgent, "memory_manager", None) if runtimeAgent else None
            if runtimeManager is not None:
                return runtimeManager
        except Exception as exc:  # noqa: BLE001 - API 装配面不可用时落离线工厂
            import logging

            logging.getLogger(__name__).debug("运行时 MemoryManager 复用查询跳过: %s", exc)
    if not db_path:
        db_path = resolveManagerSymbol(globals(), "_default_db_path_for")(agent_id)

    key = (agent_id, neuser_id, user_id, db_path)
    managerLock = resolveManagerSymbol(globals(), "_manager_lock")
    managers = resolveManagerSymbol(globals(), "_managers")
    with managerLock:
        mgr = managers.get(key)
        if mgr is None:
            mgr = MemoryManager(
                db_path=db_path,
                agent_id=agent_id,
                neuser_id=neuser_id,
                user_id=user_id,
            )
            managers[key] = mgr
        if _default_manager is None:
            _default_manager = mgr
            facade = sys.modules.get("neurova.cognitive_layers.memory_layer.manager")
            if (
                facade is not None
                and "_default_manager" in facade.__dict__
                and facade._default_manager is None
            ):
                facade.__dict__.pop("_default_manager")
        return mgr
