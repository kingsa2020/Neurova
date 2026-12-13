# -*- coding: utf-8 -*-
"""console 会话生命周期写面（批次 5 Phase 6：从 console.py 迁出）。

迁出八条会话级写路由体：

- 新建会话、拖拽排序、删除会话；
- 语义标题自动填充；
- 置顶/存档/恢复存档/重命名。

路由签名与模型仍在 `console.py`，本模块只承载实现；门面再导出保持
`console.post_console_chat_new` / `delete_chat_session` 等直接调用与源码
判据（`inspect.getsource` 读到的仍是本实现）不破。所有跨模块依赖经
`console` 门面惰性读取，`console.get_session_repository` /
`get_agent_instance` / `_find_session_target` / `_check_session_ownership`
等既有 monkeypatch 缝不变。
"""

from __future__ import annotations

import typing

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def createSession(request, current_user) -> typing.Dict[str, typing.Any]:
    """创建新会话。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    agent_id = ""
    title = "新对话"
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 空 body/非 JSON 按默认会话创建
        body = None
    if isinstance(body, dict):
        agent_id = body.get("agent_id") or ""
        title = body.get("title") or "新对话"
    from neurova.core.agent_workspaces import agent_exists

    if agent_id and not agent_exists(agent_id):
        raise HTTPException(status_code=404, detail=f"Agent '{agent_id}' 不存在")
    session_id = repo.create_session(agent_id=agent_id, user_id=user_id, title=title)
    return {"code": 0, "message": "Session created", "data": {"session_id": session_id}}


async def reorderSessions(body, request, current_user) -> typing.Dict[str, typing.Any]:
    """按用户拖拽顺序持久化会话排序。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    ordered_ids = [sid for sid in (body.ordered_ids or []) if sid]
    if not ordered_ids:
        raise HTTPException(status_code=400, detail="ordered_ids is required")
    # 越权防护:逐一校验会话归属——visible 集必须带 user_id 过滤，否则
    # 其他用户在该 agent 下的会话也会被本端点重排序（批 X1 契约对齐）
    sessions = repo.list_sessions(agent_id=body.agent_id, user_id=user_id)
    visible = {s.get("session_id") or s.get("id", "") for s in sessions}
    unknown = [sid for sid in ordered_ids if sid not in visible]
    if unknown:
        raise HTTPException(status_code=404, detail=f"Sessions not found: {unknown[:5]}")
    if not repo.set_sessions_sort_order(agent_id=body.agent_id, ordered_ids=ordered_ids):
        raise HTTPException(status_code=500, detail="Failed to persist session order")
    return {
        "code": 0,
        "message": "ok",
        "data": {"agent_id": body.agent_id, "ordered_ids": ordered_ids},
    }


async def deleteSession(session_id: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """删除指定会话。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    # 查找 session 验证 user_id（P1-F4：索引式定位替代全库扫描）
    target = repo.find_session(session_id)
    if not target:
        raise HTTPException(status_code=404, detail="Session not found")
    # user_id 校验口径不变: 空 user_id (None 或 "") 视为"共享"，允许任何已认证用户删除
    # （修复 "看得到删不掉" 死锁）
    consoleModule._check_session_ownership(target, user_id)
    agent_id = target.get("agent_id", "")
    repo.delete_session(agent_id=agent_id, session_id=session_id)
    return {"code": 0, "message": "Session deleted"}


async def autoTitleSession(session_id: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """
    会话语义标题自动填充：LLM 概括首轮对话，失败回退首条用户消息截断。

    仅当会话仍为默认标题（新对话/新建对话）时应被调用（前端判定）；
    端点为幂等重命名，失败不返回 500（标题生成内部已兜底）。
    """
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    # 审计 P1-F4：索引式定位
    target = repo.find_session(session_id)
    if not target:
        raise HTTPException(status_code=404, detail="Session not found")
    consoleModule._check_session_ownership(target, user_id)
    agent_id = target.get("agent_id", "")
    # P1-1：会话属主 ≠ agent 属主（历史会话可指向任意 agent），用其 LLM 起标题前过门
    consoleModule._gate_agent_instance(agent_id, current_user, action="生成会话标题")

    messages = repo.get_history(agent_id=agent_id, session_id=session_id)
    first_user = next((m for m in messages if m.get("role") == "user"), None)
    if first_user is None or not (first_user.get("content") or "").strip():
        raise HTTPException(status_code=400, detail="会话暂无对话内容")
    assistant_reply = next(
        (m for m in messages
         if m.get("role") == "assistant" and (m.get("content") or "").strip()),
        None,
    )

    # 函数内导入：测试可 monkeypatch neurova.session_title.generate_semantic_title
    from neurova.session_title import generate_semantic_title

    # 优先用会话 agent 的 LLM 客户端（与聊天同机制：带 provider/model 上下文）；
    # 拿不到 agent 时传 None，生成器回退多模型客户端/截断（绝不 500）。
    llm = None
    try:
        agent = consoleModule.get_agent_instance(agent_id=agent_id or "")
        llm = getattr(agent, "llm_client", None)
    except Exception:  # noqa: BLE001 - agent 不在位不阻断标题兜底
        llm = None

    title = await generate_semantic_title(
        first_user.get("content", ""),
        (assistant_reply or {}).get("content", ""),
        llm=llm,
    )
    repo.rename_session(agent_id=agent_id, session_id=session_id, title=title)
    return {
        "code": 0,
        "message": "success",
        "data": {"session_id": session_id, "title": title},
    }


async def pinSession(session_id: str, body, request, current_user) -> typing.Dict[str, typing.Any]:
    """置顶/取消置顶会话（补课 2.3）。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, session_id, user_id)
    agent_id = target.get("agent_id", "")
    if not repo.set_session_pinned(
            agent_id=agent_id, session_id=session_id, pinned=body.pinned):
        raise HTTPException(status_code=404, detail="Session files not found")
    return {
        "code": 0,
        "message": "ok",
        "data": {"session_id": session_id, "pinned": body.pinned},
    }


async def archiveSession(session_id: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """存档会话（历史列表隐藏，数据保留，可恢复）。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, session_id, user_id)
    agent_id = target.get("agent_id", "")
    if not repo.archive_session(agent_id=agent_id, session_id=session_id):
        raise HTTPException(status_code=404, detail="Session files not found")
    return {"code": 0, "message": "Session archived", "data": {"session_id": session_id}}


async def unarchiveSession(session_id: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """恢复存档会话为正常会话。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    archived = repo.list_archived_sessions()
    target = next(
        (s for s in archived
         if s.get("session_id") == session_id or s.get("id") == session_id),
        None,
    )
    if not target:
        raise HTTPException(status_code=404, detail="Archived session not found")
    consoleModule._check_session_ownership(target, user_id)
    agent_id = target.get("agent_id", "")
    if not repo.unarchive_session(agent_id=agent_id, session_id=session_id):
        raise HTTPException(status_code=404, detail="Archived session files not found")
    return {"code": 0, "message": "Session restored", "data": {"session_id": session_id}}


async def renameSession(session_id: str, body, request, current_user) -> typing.Dict[str, typing.Any]:
    """重命名指定会话。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    # 查找 session 验证 user_id（与 delete_chat_session 保持一致：空 user_id 视为共享，
    # 允许任何已认证用户重命名，避免"看得到改不了"的死锁，P2-#20）。
    # 审计 P1-F4：索引式定位
    target = repo.find_session(session_id)
    if not target:
        raise HTTPException(status_code=404, detail="Session not found")
    consoleModule._check_session_ownership(target, user_id)
    agent_id = target.get("agent_id", "")
    new_title = body.title.strip() or target.get("title", "新对话")
    repo.rename_session(agent_id=agent_id, session_id=session_id, title=new_title)
    return {
        "code": 0,
        "message": "Session renamed",
        "data": {"id": session_id, "title": new_title},
    }
