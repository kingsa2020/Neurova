# -*- coding: utf-8 -*-
"""console 会话读面辅助（批次 5 拆分 Phase 3：会话读/归属/历史同步迁出）。

从 `console.py` 迁出的四件只读/归属辅助：

- `_check_session_ownership`：会话属主判据（全仓唯一比较式）；
- `_session_summary`：会话摘要投影；
- `_find_session_target`：按 session_id 定位 + 归属校验；
- `_sync_agent_history_from_session`：删除/覆写轮次后的内存历史强制同步。

路由仍留在 `console.py`（装饰器与路由表不变），本模块只承载实现；
`console.py` 再导出同名符号，历史 `console._xxx` 引用与 monkeypatch 路径
不破（契约见 `tests/unit/api/test_console_split_contract.py`）。
"""

from __future__ import annotations

from typing import Any, Dict

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def _check_session_ownership(target: Dict[str, Any], user_id: str) -> None:
    """会话属主校验（P0-08）：空属主归主管理员，其余一律显式匹配。

    - 属主为空：归 `_adminOwnerId()`（role=admin 中 id 最小者，2026-11-18
      用户拍板，废止旧「空即共享」）；解析不出主管理员 → fail-closed 拒绝。
    - 请求者为空：无法归属身份，一律拒绝，不泄露会话内容。
    - 其余：属主与请求者显式相等才放行（下方唯一一处归属比较式是全仓
      唯一落点，test_session_ownership_single_source 钉形态）。
    """
    from neurova.post_chat_pipeline import _adminOwnerId

    target_user_id = str(target.get("user_id") or "").strip()
    user_id = str(user_id or "").strip()
    if not user_id:
        raise HTTPException(status_code=403, detail="Forbidden")
    if not target_user_id:
        target_user_id = str(_adminOwnerId() or "").strip()
    if not target_user_id or target_user_id != user_id:
        raise HTTPException(status_code=403, detail="Forbidden")


def _session_summary(s: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": s.get("session_id") or s.get("id", ""),
        "title": s.get("title", "新对话"),
        "agent_id": s.get("agent_id", ""),
        "created_at": s.get("created_at", ""),
    }


def _find_session_target(repo, session_id: str, user_id: str) -> Dict[str, Any]:
    """按 session_id 定位会话并校验 user_id 权限。

    归属判定委托 `_check_session_ownership` 单源：空属主归主管理员（role=admin
    中 id 最小者，2026-11-18 拍板废止旧「空即共享」），其余仅属主本人/管理员放行。
    """
    # 审计 P1-F4：索引式定位（原 list_sessions 全库扫描）
    target = repo.find_session(session_id)
    if not target:
        raise HTTPException(status_code=404, detail="Session not found")
    _check_session_ownership(target, user_id)
    return target


def _sync_agent_history_from_session(agent, agent_id: str, session_id: str, repo) -> None:
    """把存活 agent 的内存会话历史强制同步为 session 文件现状。

    根因: ChatPipeline._restore_session_history 只在"文件比内存长"时覆盖
    内存历史。删除/覆写轮次后文件变短 → 内存历史不收缩 → 已删轮会在
    下一轮 LLM 调用中复活（上下文污染）。此处强制重建内存历史。
    """
    if not agent:
        return
    try:
        msgs = repo.get_history(agent_id=agent_id, session_id=session_id)
        history = [
            {"role": m.get("role"), "content": m.get("content")}
            for m in msgs
            if isinstance(m, dict) and m.get("role") and m.get("content")
        ]
        agent.conversation_history = history
        ctx = getattr(agent, "_conversation_context", None)
        if ctx is not None and hasattr(ctx, "clear") and hasattr(ctx, "extend"):
            ctx.clear()
            ctx.extend(history)
        logger.info("已同步 agent 内存历史: session=%s, 消息数=%s", session_id, len(history))
    except Exception as e:  # noqa: BLE001 - 同步失败不阻断删除/覆写主链路，但要点名
        logger.warning("同步 agent 内存历史失败 (session=%s): %s", session_id, e)
