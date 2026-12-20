"""
BaseChannel 抽象接口 — 所有检索通道的基类

通道是自包含的检索单元，负责：
1. 执行特定维度的记忆检索
2. 返回标准化的 ChannelResult 列表
3. 管理自身生命周期
"""

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ChannelState(Enum):
    """通道状态"""

    INACTIVE = "inactive"
    ACTIVE = "active"
    ERROR = "error"
    DISABLED = "disabled"


@dataclass
class ChannelMetadata:
    """通道元数据"""

    name: str
    display_name: str
    description: str
    version: str = "1.0.0"
    author: str = "system"
    semantic_centroid: Optional[List[float]] = None
    capabilities: List[str] = field(default_factory=list)


@dataclass
class ChannelResult:
    """通道检索结果"""

    memory_id: str
    content: str
    score: float
    channel: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: Optional[str] = None


class BaseChannel(ABC):
    """通道抽象基类"""

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config = config or {}
        self._state = ChannelState.INACTIVE
        self._logger = logging.getLogger(f"channel.{self.metadata.name}")

    @property
    @abstractmethod
    def metadata(self) -> ChannelMetadata:
        pass

    @abstractmethod
    async def retrieve(self, query: str, limit: int = 10, weight: float = 1.0, **kwargs) -> List[ChannelResult]:
        pass

    async def initialize(self) -> bool:
        self._state = ChannelState.ACTIVE
        return True

    async def shutdown(self) -> None:
        self._state = ChannelState.INACTIVE

    def get_state(self) -> ChannelState:
        return self._state

    def update_config(self, config: Dict[str, Any]) -> None:
        self._config.update(config)


def resolveRecallEngine(kwargs: Optional[Dict[str, Any]]) -> Any:
    """解析内置通道委托的规范召回引擎。

    Phase 1 插件路径注入所属引擎（``recall_engine``）；独立调用只传
    ``memory_manager`` 时构造 legacy 模式引擎，仍走同一份 ``_channel_*``
    实现，不保留第二套通道逻辑。
    """
    engine = (kwargs or {}).get("recall_engine")
    if engine is not None:
        return engine
    memory_manager = (kwargs or {}).get("memory_manager")
    if memory_manager is None:
        return None
    from ..neurova_recall import NeurovaRecallEngine

    return NeurovaRecallEngine(memory_manager=memory_manager, use_plugins=False)


def recalledToChannelResults(
    memories: List[Any],
    channelName: str,
    weight: float = 1.0,
    limit: Optional[int] = None,
) -> List[ChannelResult]:
    """把规范通道的 RecalledMemory 转为 ChannelResult（仅做契约适配）。"""
    results = [
        ChannelResult(
            memory_id=str(getattr(memory, "memory_id", "") or ""),
            content=str(getattr(memory, "content", "") or ""),
            score=float(getattr(memory, "score", 0.0) or 0.0) * float(weight),
            channel=channelName,
            metadata=dict(getattr(memory, "metadata", None) or {}),
        )
        for memory in (memories or [])
    ]
    if limit is not None:
        return results[:limit]
    return results
