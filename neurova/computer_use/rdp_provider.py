"""直连已装配 neurova-guest-agent 远程机器的会话提供者（历史名 RDP provider）

诚实命名（§3.3-13）：本模块**没有 RDP 协议/显示客户端**——它只是控制面 HTTP
（GuestAgentClient → 来宾 guest agent），RDP 凭据键（rdp::endpoint：host/port/
token，设置面 /v1/settings/rdp-credentials）仅用于定位端点与人工查看/接管。
类名以 GuestAgentDirectProvider 为准；RdpDirectProvider 为旧名别名（同对象，
不并存第二份实现）；build_provider("rdp") 与 "guest-agent" 均返回本类
（设置键/凭据键保持 rdp 兼容）。

把用户已授权、已安装 neurova-guest-agent 的远程机器当作会话后端——**不造池、
不 spawn**。fail-closed：无授权端点即拒（不凭空连机器）。destroy 是 no-op——
绝不关停用户真机。
"""

from __future__ import annotations

import uuid
from typing import Any, Callable, Dict, Optional

from neurova.core.logger import get_logger
from neurova.computer_use.session_pool import DesktopSession, SessionProvider

logger = get_logger(__name__)


class GuestAgentDirectProvider(SessionProvider):
    """既有远程机器（预装 guest agent）的直连提供者（HTTP 控制面，不含 RDP 协议）。

    Args:
        endpoint_resolver: user_id → {host, port, token} 解析器；默认从凭据分桶读。
    """

    def __init__(self, endpoint_resolver: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None):
        self._resolve = endpoint_resolver or self._resolve_from_credentials

    @staticmethod
    def _resolve_from_credentials(user_id: str) -> Optional[Dict[str, Any]]:
        try:
            from neurova.web_reach.credentials import get_credential_store

            ep = get_credential_store().get_rdp_endpoint(user_id) or {}
            if ep.get("host"):
                return {
                    "host": ep["host"],
                    "port": int(ep.get("port") or 8765),
                    "token": ep.get("token") or "",
                }
        except Exception as e:  # noqa: BLE001
            logger.debug("远端 guest 凭据解析失败（user=%s）: %s", user_id, e)
        return None

    def create(self, user_id: str) -> DesktopSession:
        ep = self._resolve(user_id)
        if not ep or not ep.get("host"):
            raise RuntimeError(f"用户 {user_id} 未授权直连远程桌面端点")
        host = str(ep["host"])
        port = int(ep.get("port") or 8765)
        token = str(ep.get("token") or "")
        # host/port 来自凭据分桶，属凭据派生值，不进日志（CodeQL #791
        # py/clear-text-logging-sensitive-data）；只记 user_id 作为定位锚点。
        logger.info("GuestAgent 直连会话已建立: %s", user_id)
        return DesktopSession(
            session_id=f"rdp-{user_id}-{host}-{uuid.uuid4().hex[:8]}",
            base_url=f"http://{host}:{port}",
            token=token,
            user_id=user_id,
        )

    def destroy(self, session: DesktopSession) -> None:
        # 绝不关停/改动用户既有机器——仅释放本侧引用
        # session_id 内嵌凭据派生 host，同样不落日志；只记 user_id。
        logger.debug("GuestAgent 直连会话归还（不触碰远端）: %s", session.user_id)


#: 历史名别名（同一对象，不并存第二份实现）
RdpDirectProvider = GuestAgentDirectProvider

__all__ = ["GuestAgentDirectProvider", "RdpDirectProvider"]
