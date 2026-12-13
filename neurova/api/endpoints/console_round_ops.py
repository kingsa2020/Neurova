# -*- coding: utf-8 -*-
"""console 轮次写面（批次 5 Phase 5：删除轮次/分叉/检查点从 console.py 迁出）。

迁出三条轮次级写路由体：

- 删除一轮（user + 相邻 assistant）并清该轮记忆、同步 agent 内存历史；
- 会话分叉（按 until_timestamp 截取历史复制为新会话）；
- 消息检查点（写/清 metadata.checkpoint）。

路由签名与模型仍在 `console.py`，本模块只承载实现；门面再导出保持
`console.delete_chat_round` / `fork_chat_session` / `set_chat_checkpoint`
的直接调用与 monkeypatch 缝不破。所有跨模块依赖经 `console` 门面惰性读取。
"""

from __future__ import annotations

import typing

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def deleteRound(session_id: str, timestamp: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """删除一轮对话（user 消息 + 相邻 assistant 回复）。

    同时清除该轮对应的记忆并同步存活 agent 的内存会话历史，
    否则 agent 仍会"记得"已删除的轮次。前端"编辑最后一条用户消息"
    也复用本端点（删旧轮 → 走原发送链路重发 → 管线写入新轮记录与记忆）。
    """
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, session_id, user_id)
    agent_id = target.get("agent_id", "")
    # P1-1：轮次删除会清该 agent 的记忆并同步其内存历史，实例在而身份不可访问先 403
    consoleModule._gate_agent_instance(agent_id, current_user, action="删除会话轮次")

    deleted = repo.delete_round(agent_id=agent_id, session_id=session_id, timestamp=timestamp)
    if not deleted:
        raise HTTPException(status_code=404, detail="Round not found")

    # 记忆清除 + 内存历史同步（best-effort，不改变 session 删除结果）
    try:
        agent = consoleModule.get_agent_instance(agent_id=agent_id or "")
    except Exception as e:  # noqa: BLE001 - agent 不在位不阻断删除
        logger.warning("获取 agent 实例失败 (session=%s): %s", session_id, e)
        agent = None

    if agent is not None:
        user_content = next(
            (m.get("content", "") for m in deleted if m.get("role") == "user"), "")
        assistant_content = next(
            (m.get("content", "") for m in deleted if m.get("role") == "assistant"), "")
        memory_agent = getattr(agent, "memory_agent", None)
        if memory_agent is not None and hasattr(memory_agent, "delete_round_memories"):
            try:
                purged = memory_agent.delete_round_memories(
                    session_id=session_id,
                    user_input=user_content,
                    agent_response=assistant_content,
                    approx_ts=timestamp,
                )
                logger.info("轮次记忆已清除: session=%s, 条数=%s", session_id, purged)
            except Exception as e:  # noqa: BLE001 - 记忆清除失败不改变删除结果
                logger.warning("删除轮次记忆失败 (session=%s): %s", session_id, e)
        consoleModule._sync_agent_history_from_session(agent, agent_id, session_id, repo)

    return {"code": 0, "message": "Round deleted", "data": {"deleted": len(deleted)}}


async def forkSession(session_id: str, body, request, current_user) -> typing.Dict[str, typing.Any]:
    """会话分叉：按 until_timestamp 截取历史复制为新会话。

    双路定位（timestamp / metadata.client_timestamp）与删除轮次同一套规则；
    分叉出的新会话独立演进，原会话不动。agent 内存历史不注入（由新会话
    首轮对话按正常链路加载 session 历史）。
    """
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, session_id, user_id)
    agent_id = target.get("agent_id", "")

    history = repo.get_history(agent_id=agent_id, session_id=session_id)
    if body.until_timestamp:
        cut = None
        for idx, msg in enumerate(history):
            ts = msg.get("timestamp", "")
            meta_ts = (msg.get("metadata") or {}).get("client_timestamp", "")
            if ts == body.until_timestamp or (meta_ts and meta_ts == body.until_timestamp):
                cut = idx + 1  # 含该条
                break
        if cut is None:
            raise HTTPException(
                status_code=400, detail="until_timestamp not found in session history")
        copied = history[:cut]
    else:
        copied = list(history)

    fork_title = (body.title or "").strip() or f"{target.get('title', '新对话')} (分叉)"
    new_session_id = repo.create_session(
        agent_id=agent_id, user_id=user_id, title=fork_title)
    for msg in copied:
        repo.save_message(
            agent_id=agent_id,
            session_id=new_session_id,
            role=str(msg.get("role", "user")),
            content=str(msg.get("content", "")),
            metadata=(msg.get("metadata") or None) or None,
            # 属主随写声明：原先只靠上一行 create_session(user_id=…) 建好带属主的文件
            # 才没丢——顺序依赖不是契约（见 test_session_writer_declares_owner.py）
            user_id=user_id,
        )

    return {
        "code": 0,
        "message": "Session forked",
        "data": {
            "new_session_id": new_session_id,
            "copied_messages": len(copied),
            "title": fork_title,
        },
    }


async def setCheckpoint(body, request, current_user) -> typing.Dict[str, typing.Any]:
    """消息钩子/检查点：写消息 metadata.checkpoint。

    前端在消息操作条设/撤钩子；加载历史时读取 metadata 渲染锚点标记。
    复用 feedback 的双路定位契约。
    """
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, body.session_id, user_id)
    agent_id = target.get("agent_id", "")

    ok = repo.update_message_metadata(
        agent_id=agent_id,
        session_id=body.session_id,
        timestamp=body.timestamp,
        metadata_patch={"checkpoint": bool(body.active)},
    )
    if not ok:
        raise HTTPException(status_code=404, detail="Message not found")
    return {"code": 0, "message": "ok", "data": {"checkpoint": bool(body.active)}}
