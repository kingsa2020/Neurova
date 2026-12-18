# -*- coding: utf-8 -*-
"""console 存量只读面（批次 5 Phase 7：从 console.py 迁出）。

迁出六条只读路由体：

- 聊天历史、会话时间线、会话列表、存档会话列表；
- 反馈统计（sidecar 聚合）；
- 运行中任务快照（进程任务 + 持久台账四档计数）。

路由签名与查询模型仍在 `console.py`，本模块只承载实现；门面再导出保持
直接调用与源码判据（改为「门面委托 + 实现模块含仓储调用」双断言）不破。
依赖经 `console` 门面惰性读取，既有 monkeypatch 缝不变。
"""

from __future__ import annotations

import typing

from fastapi import HTTPException

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def getHistory(session_id: str, request, current_user) -> typing.Dict[str, typing.Any]:
    """获取聊天历史。"""
    from neurova.api.endpoints import console as consoleModule

    repo = consoleModule.get_session_repository()
    # 归属校验（根因修复 2026-09-07：原实现无鉴权可读任意会话）
    consoleModule._find_session_target(
        repo, session_id, consoleModule._get_user_id(request, current_user))
    # history 端点没有 agent_id 参数，用空字符串查询（SessionManager 支持）
    messages = repo.get_history(agent_id="", session_id=session_id)
    if not messages:
        # 尝试扫描所有 agent 目录（session_id 唯一）
        sessions = repo.list_sessions()
        matched = [
            s for s in sessions
            if s.get("session_id") == session_id or s.get("id") == session_id
        ]
        if not matched:
            raise HTTPException(status_code=404, detail="Session not found")
        agent_id = matched[0].get("agent_id", "")
        messages = repo.get_history(agent_id=agent_id, session_id=session_id)
    return {
        "code": 0,
        "message": "success",
        "data": {"messages": messages, "session_id": session_id},
    }


async def getTimeline(
    session_id: str, request, limit: int, offset: int, current_user,
) -> typing.Dict[str, typing.Any]:
    """会话时间线（SSE 事件的 append-only JSONL 只读重放面）。

    limit>0 取剩余范围内最近 N 条；offset 跳过前 N 条（total 恒为全量条数）。
    归属校验与 history 端点同规。
    """
    from neurova.api.endpoints import console as consoleModule
    from neurova.session_manager import sliceTimelineEvents

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    target = consoleModule._find_session_target(repo, session_id, user_id) or {}
    agent_id = str(target.get("agent_id", ""))
    readPage = getattr(repo, "readTimelinePage", None)
    if callable(readPage):
        page = readPage(agent_id, session_id, limit=limit, offset=offset)
        events = page.get("events") or []
        total = int(page.get("total") or 0)
    else:
        read_tl = getattr(repo, "read_timeline", None)
        fullEvents = read_tl(agent_id, session_id, limit=0) if callable(read_tl) else []
        total = len(fullEvents)
        events = sliceTimelineEvents(fullEvents, limit=limit, offset=offset)
    return {
        "code": 0,
        "message": "success",
        "data": {"session_id": session_id, "events": events, "total": total},
    }


async def listSessions(
    agent_id: str, request, current_user,
) -> typing.Dict[str, typing.Any]:
    """列出所有会话（按 agent_id 过滤），只回摘要不携消息正文。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    sessions = repo.list_sessions(agent_id=agent_id, user_id=user_id)
    # 区分群聊与单聊：过滤掉协作房间会话（session_id 以 project_ 前缀），
    # 群记录只在协作房间页按 room_id 读取，不混入单聊侧栏。
    sessions = [
        s for s in sessions
        if not str(s.get("session_id") or s.get("id", "")).startswith("project_")
    ]
    # 只返回摘要信息，不返回完整消息列表
    summaries = [
        {
            "id": s.get("session_id") or s.get("id", ""),
            "title": s.get("title", "新对话"),
            "agent_id": s.get("agent_id", ""),
            "created_at": s.get("created_at", ""),
            "updated_at": s.get("updated_at", ""),
            "pinned": bool(s.get("pinned", False)),
            "sort_order": int(s.get("sort_order", 0) or 0),
            "source_channel": s.get("source_channel", ""),
            "channel_name": s.get("channel_name", ""),
        }
        for s in sessions
    ]
    return {
        "code": 0,
        "message": "success",
        "data": {"sessions": summaries, "total": len(summaries)},
    }


async def listArchived(
    agent_id: str, request, current_user,
) -> typing.Dict[str, typing.Any]:
    """列出存档会话。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    sessions = repo.list_archived_sessions(agent_id=agent_id, user_id=user_id)
    summaries = [consoleModule._session_summary(s) for s in sessions]
    return {
        "code": 0,
        "message": "success",
        "data": {"sessions": summaries, "total": len(summaries)},
    }


async def getFeedbackStats(
    request, current_user, agent_id: str, limit: int,
) -> typing.Dict[str, typing.Any]:
    """点赞/点踩统计（按 agent 聚合，供回复质量分析看板）。

    B-9 v2（sidecar 索引）：经 repo.get_feedback_aggregate 走会话摘要
    sidecar 索引聚合——计数 O(索引)、明细取索引内最近反馈条目，
    不再逐会话 get_history 全量拉消息正文。响应契约字段不变。
    """
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    repo = consoleModule.get_session_repository()
    try:
        agg = repo.get_feedback_aggregate(
            agent_id=agent_id, user_id=user_id, limit=limit)
    except Exception as e:  # noqa: BLE001 - 聚合失败按空读数，不阻断看板
        logger.warning("feedback stats 聚合失败: %s", e)
        agg = {"like": 0, "dislike": 0, "recent": [], "sessions_scanned": 0}

    like = agg.get("like", 0)
    dislike = agg.get("dislike", 0)
    return {
        "code": 0,
        "message": "success",
        "data": {
            "agent_id": agent_id,
            "sessions_scanned": agg.get("sessions_scanned", 0),
            "total_feedback": like + dislike,
            "like": like,
            "dislike": dislike,
            "recent": agg.get("recent", [])[:20],
        },
    }


async def listRunningTasks(request, current_user) -> typing.Dict[str, typing.Any]:
    """运行中任务快照（B3-3 后台任务面板数据源；P0-2 任务跟踪器）。

    `run_ledger` 是**持久台账**的四档计数：进程内快照只看得见"这个进程还在跑的任务"，
    而 `AgentRunStore.stats()` 早就算好了 running/queued/parked/terminal 却全仓无人取——
    运维面板因此看不到"库里还挂着几条待办"，尤其是重启后那些被收敛成终态的行。
    parked 单列不可折进 terminal：那是"等人续跑"，报成"已结束"就是把待办说成完成。
    """
    del request, current_user
    from neurova.core.agent_run_store import get_agent_run_store
    from neurova.core.task_tracker import get_task_tracker

    tasks = get_task_tracker().snapshot_async_tasks()
    return {
        "code": 0,
        "message": "success",
        "data": {
            "tasks": tasks,
            "total": len(tasks),
            "run_ledger": get_agent_run_store().stats(),
        },
    }
