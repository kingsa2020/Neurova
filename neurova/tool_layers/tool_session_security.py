"""不可信会话凭据面隔离契约。"""
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "TOOL_UNTRUSTED_SESSION_CODE", "_CREDENTIAL_GATED_TOOLS",
    "toolUntrustedSessionResult", "untrustedSessionContext",
]


TOOL_UNTRUSTED_SESSION_CODE = "TOOL_UNTRUSTED_SESSION"


_CREDENTIAL_GATED_TOOLS = frozenset({"computer_ssh_exec"})


def toolUntrustedSessionResult(toolName: str = "") -> Dict[str, Any]:
    """U17 结构化拒绝（稳定形状）。

    正文是**通用**拒绝语：不回显目标主机、不提及凭据是否已配置——
    不可信会话连"这台主机有没有凭据"都无权得知。
    """
    reason = "当前会话为分享/来宾（不可信）上下文，凭据类工具不可用"
    return {
        "success": False,
        "error_code": TOOL_UNTRUSTED_SESSION_CODE,
        "reason": reason,
        "error": reason + (f"（{toolName} 已被拒绝）" if toolName else ""),
    }


def untrustedSessionContext(user_id: Optional[str] = None) -> bool:
    """U17 会话信任级判定（单一入口）：分享/来宾（untrusted）会话返回 True。

    复用既有身份面（不新造第二套用户/角色体系），只认**正向证据**：
    - 身份为空或字面 guest/anonymous → 不可信（无身份不给凭据面）；
    - user_model 持久角色 role == "guest"（JWT 签发同源）→ 不可信；
    - user_group_model 访客组（UserGroupType.GUEST）成员 → 不可信。
    非数值合成身份（default/测试替身/渠道合成 id）与库中无记录者无正向证据，
    按可信处置——凭据面另有治理预检/审批/主机确认等闸口，本层只加
    "来宾会话不可用凭据"这一道。用户库查询故障时 fail-closed（宁可拒）。
    """
    uid = str(user_id or "").strip()
    if not uid or uid.lower() in ("guest", "anonymous"):
        return True
    try:
        numericId = int(uid)
    except (TypeError, ValueError):
        return False
    try:
        from neurova.auth.user_model import UserModel

        row = UserModel().get_user_by_id(numericId)
    except Exception as e:  # noqa: BLE001 - 身份面故障按 fail-closed（宁可拒）
        logger.warning("会话信任级查询失败（fail-closed 拒绝凭据面）: %s", e)
        return True
    if row is None:
        return False
    role = (row.get("role") if isinstance(row, dict)
            else getattr(row, "role", "")) or ""
    if str(role).strip().lower() == "guest":
        return True
    username = (row.get("username") if isinstance(row, dict)
                else getattr(row, "username", "")) or ""
    try:
        from neurova.auth.user_group_model import UserGroupType, get_user_group_manager

        groups = get_user_group_manager().get_groups_for_user(str(username)) or []
        if any(getattr(g, "group_type", None) == UserGroupType.GUEST for g in groups):
            return True
    except Exception as e:  # noqa: BLE001 - 组面故障不改变角色判定结论
        logger.debug("访客组判定跳过: %s", e)
    return False
