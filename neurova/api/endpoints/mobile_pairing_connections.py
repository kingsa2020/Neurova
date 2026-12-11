# -*- coding: utf-8 -*-
"""移动配对 WS 连接管理域（T6 第三刀从 mobile_pairing.py 迁出）。

`MobileConnectionManager` 单例（单用户连接上限/按用户收发/广播）与
`MAX_CONNECTIONS_PER_USER` 别名。路由与 WS handler 仍留在 mobile_pairing.py，
由其再导出同名符号——`mp.MobileConnectionManager._instance` 的历史重置缝不破。
"""

from __future__ import annotations

import threading
from typing import Dict, Optional, Set

from fastapi import WebSocket

from neurova.core.logger import get_logger
from neurova.tunnel import protocol

logger = get_logger(__name__)

#: 单用户 WS 连接上限（口径出处在 protocol，此处只做本地别名）
MAX_CONNECTIONS_PER_USER = protocol.MAX_CONNECTIONS_PER_USER


class MobileConnectionManager:
    """移动设备 WebSocket 连接管理器"""

    _instance: Optional["MobileConnectionManager"] = None
    # 懒建单例的双检锁（AGENTS.md §3）：RLock 允许构造链回落到同一入口
    _instanceLock = threading.RLock()

    def __init__(self):
        if MobileConnectionManager._instance is not None:
            raise RuntimeError("Use get_instance() instead")
        self._connections: Dict[str, WebSocket] = {}
        self._user_connections: Dict[str, Set[str]] = {}  # user_id -> set of connection_ids

    @classmethod
    def get_instance(cls) -> "MobileConnectionManager":
        if cls._instance is None:
            with cls._instanceLock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    async def connect(self, websocket: WebSocket, user_id: str, connection_id: str) -> bool:
        """建立连接

        审计修复 (P2-12): 单用户连接数超 MAX_CONNECTIONS_PER_USER 时拒绝
        （不 accept），返回 False 由调用方关闭, 防止单用户耗尽连接资源。
        """
        if len(self._user_connections.get(user_id, set())) >= MAX_CONNECTIONS_PER_USER:
            logger.warning("用户 %s 连接数已达上限 %s, 拒绝新连接", user_id, MAX_CONNECTIONS_PER_USER)
            return False

        await websocket.accept()
        self._connections[connection_id] = websocket

        if user_id not in self._user_connections:
            self._user_connections[user_id] = set()
        self._user_connections[user_id].add(connection_id)

        logger.info("Mobile WebSocket connected: %s for user %s", connection_id, user_id)
        return True

    def disconnect(self, connection_id: str, user_id: str):
        """断开连接"""
        self._connections.pop(connection_id, None)
        if user_id in self._user_connections:
            self._user_connections[user_id].discard(connection_id)
            if not self._user_connections[user_id]:
                del self._user_connections[user_id]

        logger.info("Mobile WebSocket disconnected: %s", connection_id)

    async def send_to_user(self, user_id: str, message: dict):
        """向指定用户的所有连接发送消息"""
        if user_id not in self._user_connections:
            return

        connection_ids = list(self._user_connections[user_id])
        for conn_id in connection_ids:
            ws = self._connections.get(conn_id)
            if ws:
                try:
                    await ws.send_json(message)
                except Exception:
                    self.disconnect(conn_id, user_id)

    async def broadcast(self, message: dict):
        """向所有连接广播消息"""
        for conn_id, ws in list(self._connections.items()):
            try:
                await ws.send_json(message)
            except Exception:
                # 清理断开的连接
                user_id = None
                for uid, conn_ids in self._user_connections.items():
                    if conn_id in conn_ids:
                        user_id = uid
                        break
                if user_id:
                    self.disconnect(conn_id, user_id)

    def get_online_count(self) -> int:
        """获取在线连接数"""
        return len(self._connections)
