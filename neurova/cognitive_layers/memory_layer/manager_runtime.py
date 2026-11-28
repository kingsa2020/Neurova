"""MemoryManager 共享事件总线与身份属性。"""
from __future__ import annotations

from typing import Any, Dict

from neurova.cognitive_layers.memory_layer.bus_event import MemoryEventName
from neurova.core.event_bus import get_event_bus

from neurova.cognitive_layers.memory_layer.manager_compat import resolveManagerSymbol

__all__ = ("get_event_bus",)


class MemoryRuntimeMixin:
    def _publishMemoryEvent(self, eventName: str, payload: Dict[str, Any]) -> None:
        """记忆域事件的唯一投递口：走共享总线，本地计数供 `get_stats()` 读。

        原形态是每个 manager 在构造期各自 new 一条私有总线实例，五处投递全发在外部
        拿不到的对象上（其出口 `bus` 属性零调用方）。所以 §6-12 记的"只发不订"实情是
        **订阅方根本订不到**，不是没人想订。
        """
        self._memoryEventsPublished += 1
        resolveManagerSymbol(globals(), "get_event_bus")().publish(eventName, payload, source="memory_manager")

    def _memoryBusHandlerCount(self) -> int:
        """共享总线上对本域事件名的订阅者总数（读数按常量表全量取，新增名不会漏计）"""
        bus = resolveManagerSymbol(globals(), "get_event_bus")()
        return sum(len(bus.get_subscribers(n)) for n in MemoryEventName.ALL)

    @property
    def agent_id(self) -> str:
        return self._agent_id

    @property
    def neuser_id(self) -> str:
        return self._neuser_id

    @property
    def user_id(self) -> str:
        return self._user_id
