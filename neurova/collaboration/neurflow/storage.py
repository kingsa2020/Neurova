# -*- coding: utf-8 -*-
"""Neurflow 存储层门面：组合各领域 mixin，保留既有 NeurflowStorage 公开 API。

领域实现位于 `storage_domains/`：
- base：连接/建表/迁移/统计
- workflows / workflow_versions：工作流定义与版本/安全版本
- triggers：触发器与 Webhook 投递
- nodes：节点定义与节点版本
- executions：执行实例与检查点
- agents：Agent 注册信息
- store_connections：店铺连接注册表
"""
from __future__ import annotations

from .storage_domains.agents import AgentStorageMixin
from .storage_domains.base import NeurflowStorageBase
from .storage_domains.executions import ExecutionStorageMixin
from .storage_domains.nodes import NodeStorageMixin
from .storage_domains.store_connections import StoreConnectionStorageMixin
from .storage_domains.triggers import TriggerStorageMixin
from .storage_domains.workflow_versions import WorkflowVersionStorageMixin
from .storage_domains.workflows import WorkflowStorageMixin


class NeurflowStorage(
    WorkflowStorageMixin,
    WorkflowVersionStorageMixin,
    TriggerStorageMixin,
    NodeStorageMixin,
    ExecutionStorageMixin,
    AgentStorageMixin,
    StoreConnectionStorageMixin,
    NeurflowStorageBase,
):
    """Neurflow SQLite 存储管理器（领域 mixin 组合门面）"""


__all__ = ["NeurflowStorage"]
