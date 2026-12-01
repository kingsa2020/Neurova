"""控制台运行台账、工具结果与蜂群只读面。"""
import asyncio
import typing
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from neurova.api.deps import get_current_user
from neurova.api.endpoints import defaultAgentId, get_agent_instance
from neurova.session_repository import get_session_repository

router = APIRouter()


@router.get("/chat/runs")
async def get_console_chat_runs(
    session_id: str,
    request: Request,
    limit: int = Query(default=20, ge=1, le=200),
    scope: str = Query(default="turns", pattern="^(turns|subagents)$"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """回合台账的读面：SSE 是一次性的，刷新或重启后"这条正等人续跑"必须还能查到。

    只回状态与原因，不回消息内容——`resume_payload` 里是用户原文，它只在行确实
    挂着时存在于库里，且这个列表端点不是取回原文的地方。

    `task`（`message_digest` 那份摘要）**只在 `scope=subagents` 投出**：子任务小窗
    刷新后要显示"这条在做什么"，缺它只剩一个 id、回读等于没回读；而回合面（默认
    `scope=turns`）里这个键就是这一轮的用户输入原文，把它投出去等于在列表端点
    泄回原文——同一张表的两个读法口径不同，键的取舍随之不同（2026-10-12 实测：
    未分流时 `GET /chat/runs?session_id=…` 会把 "park-me" 整句带出去）。
    """
    from neurova.api.endpoints import console as console_api
    from neurova.core import agent_run_store as _ars

    if not _ars.run_gate_enabled():
        raise HTTPException(
            status_code=503,
            detail="run 台账已关闭（NEUROVA_RUN_GATE=off），无 run 读面",
        )
    user_id = console_api._get_user_id(request, current_user)
    # scope=subagents 查的是"这次对话派出去的子任务"（键是发起者会话），与
    # scope=turns 的"这个会话跑过哪些回合"（键是该会话自己）是两条不同的问法；
    # 同一张表、同一个读面，不另开一条子任务端点（§6-78 L 条）。
    if scope == "subagents":
        rows = await asyncio.to_thread(
            _ars.get_agent_run_store().list_subagent_runs, session_id, limit)
    else:
        rows = await asyncio.to_thread(_ars.get_agent_run_store().list_runs, session_id, limit)
    if not console_api._isAdminIdentity(current_user):
        # 归属判定只许一处实现（教义第 6 条）：逐行交给会话那条同一谓词
        # `_check_session_ownership`，这里不再本地重写比较式
        for row in rows:
            console_api._check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)
    return {
        "code": 0,
        "message": "success",
        "data": {
            "session_id": session_id,
            "scope": scope,
            "runs": [
                {
                    "run_id": r.get("run_id"),
                    "status": r.get("status"),
                    # 阶段由事实反推（`agent_run_store.deriveRunStage`）：字段与心跳/
                    # 租约打架时读面取事实，前端据此认「等人」而不是只认存储状态
                    "stage": _ars.deriveRunStage(r),
                    "park_reason": r.get("park_reason") or "",
                    # 刷新后仍要能看见"钉住了谁、请求的是谁"；只投模型名，不投原文
                    "park_details": console_api._parkDetailsForRow(r),
                    "error_type": r.get("error_type") or "",
                    "subagent_id": r.get("subagent_id") or "",
                    "agent_id": r.get("agent_id") or "",
                    # 子任务面才投 `task`（见 docstring）：窗口标题要显示"这条在做什么"，
                    # digest 就是 intake 时存的 task 摘要。回合面里它是用户原文，不投。
                    **({"task": r.get("message_digest") or ""} if scope == "subagents" else {}),
                    "attempt": int(r.get("attempt") or 0),
                    "cancel_requested": bool(r.get("cancel_requested")),
                    "created_at": r.get("created_at"),
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                }
                for r in rows
            ],
        },
    }


@router.get("/chat/tools/{task_id}/result")
async def get_console_tool_result(
    task_id: str,
    request: Request,
    session_id: str = Query(default=""),
    agent_id: str = Query(default=""),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """后台工具完成结果的限时查询面（对照批 B7）。

    ToolCoordinator 的 `_completed` 是内存有界留存，转后台工具的完成通知走
    一次性 SSE——刷新/重启后就只能在这里查。归属双层 fail-closed：entry 的
    盖章 session_id 必须与查询 session_id 精确一致（coordinator 层判）；
    会话 owner 非空时还须与调用者一致（空=共享，与 /chat/runs 同一谓词）。
    """
    from neurova.api.endpoints import console as console_api
    user_id = console_api._get_user_id(request, current_user)
    agent = get_agent_instance(agent_id)
    if agent is None or not hasattr(agent, "tool_executor"):
        raise HTTPException(status_code=404, detail="agent 不存在")
    coordinator = agent.tool_executor.tool_coordinator
    entry = coordinator.getCompletedEntry(task_id, session_id=session_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="无此任务结果或已过期")
    sess = get_session_repository().get_session(agent_id or defaultAgentId(), session_id)
    # SessionRecord 对象与 dict 两种返回形态都兼容（教义：一处口径，不按调用方分叉）
    if isinstance(sess, dict):
        owner = str(sess.get("user_id") or "")
    else:
        owner = str(getattr(sess, "user_id", "") or "")
    console_api._check_session_ownership({"user_id": owner}, user_id)
    return {"code": 0, "message": "success", "data": entry}


@router.get("/chat/subagents/{subagent_id}/events")
async def get_console_subagent_events(
    subagent_id: str,
    request: Request,
    after_seq: Optional[int] = None,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """子任务事件账本读面（H-4 闭环）：该 run 的全程事件 + 因果链。

    账本（JSONL 归档）独立于台账与内存逐出——run 被逐出后仍可查。归属判定
    与 runs 读面同一谓词（`_check_session_ownership`，教义第 6 条）：台账行在
    → 按行内 user_id 判；台账无行（gate off/早期运行）→ 非管理员 fail-closed。
    C2 接线：事件读数经 G3 收敛面（NeuacpMemberSurface.snapshot）取数——
    同一账本单源，读面换道、响应形状不变。

    M5：带 ``after_seq`` 时改走全局事件库游标增量重放（A2 replayThrough 的
    生产消费点）——``mode=replay``，返回 ``high_water``/``degraded``；
    ``degraded=true``（游标过旧/超预算）时调用方应回退全量（不带 after_seq）
    读法，绝不部分回放。
    """
    from neurova.api.endpoints import console as console_api
    from neurova.core import agent_run_store as _ars

    user_id = console_api._get_user_id(request, current_user)
    row = await asyncio.to_thread(
        _ars.get_agent_run_store().get_run_by_subagent, subagent_id)
    if not console_api._isAdminIdentity(current_user):
        if row is None:
            raise HTTPException(status_code=403, detail="Forbidden")
        console_api._check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)

    if after_seq is not None:
        from neurova.agent.swarm import getSwarmEventStore

        replay = await asyncio.to_thread(
            lambda: getSwarmEventStore().replayThrough(
                int(after_seq), stream_id=subagent_id))
        events = replay.get("events", [])
        return {
            "code": 0,
            "message": "success",
            "data": {
                "subagent_id": subagent_id,
                "mode": "replay",
                "high_water": replay.get("high_water", 0),
                "degraded": replay.get("degraded", False),
                "count": len(events),
                "events": events,
            },
        }

    # C2 接线（G3 收敛面）：读数换道经 memberSurface().snapshot()——run 在册
    # 走面，已逐出的存量 run 由面内以最小标识补位（账本读数不设能力维度）。
    from neurova.agent.swarm import get_swarm_manager

    def _readEventsViaSurface():
        return get_swarm_manager().memberSurface(subagent_id).snapshot()

    events = await asyncio.to_thread(_readEventsViaSurface)
    return {
        "code": 0,
        "message": "success",
        "data": {"subagent_id": subagent_id, "count": len(events), "events": events},
    }


class SwarmLineageDeleteRequest(BaseModel):
    """谱系审计批量删除请求（subagent_ids 非空才有意义）。"""

    subagent_ids: List[str] = Field(min_length=1)


@router.post("/chat/swarm/lineage-audit/delete")
async def delete_swarm_lineage_audit(
    request: Request,
    body: SwarmLineageDeleteRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """M8 谱系审计批量删除（admin 门）：按 subagent_id 清台账行 + 事件账本。

    谱系行是 run 台账 + H-4 事件 JSONL 的聚合投影——二者必须同批删：
    只删台账行留账本孤儿（下次聚合又把空壳行拼回），只删账本留幽灵行
    （审计面永远显示 0 事件）。未知 subagent_id 静默跳过（幂等）。
    """
    from neurova.api.endpoints import console as console_api
    if not console_api._isAdminIdentity(current_user):
        raise HTTPException(status_code=403, detail="Forbidden")
    from neurova.core import agent_run_store as _ars
    from neurova.agent.swarm_event_log import _eventsPath

    def _purge():
        store = _ars.get_agent_run_store()
        deleted = 0
        for sid in body.subagent_ids:
            sid = str(sid or "").strip()
            if not sid:
                continue
            deleted += store.deleteRun(sid)
            # H-4 一手账本同批删除（账本文件随 run 走）
            ev_path = _eventsPath(sid)
            if ev_path.exists():
                try:
                    ev_path.unlink()
                except OSError:
                    pass  # 删不掉不阻断：台账已删，聚合不再读它
        return deleted

    deleted = await asyncio.to_thread(_purge)
    return {"code": 0, "message": "success", "data": {"deleted": deleted},
            "request_id": getattr(request.state, "request_id", "")}


@router.get("/chat/swarm/lineage-audit")
async def get_console_swarm_lineage_audit(
    request: Request,
    tenant_id: str = "",
    room_id: str = "",
    limit: int = 50,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """M8（修复计划 2026-11-21）：lineage 租户/房间维度审计聚合读面（admin 门）。

    H-4 事件的 lineage（tenant_id/room_id/agent_path/depth）此前只写不读；
    本面按租户段/项目标（room_id=project_id 等式）聚合台账 run 行与各 run 的
    H-4 事件族计数 + 谱系样本，供跨租户审计。非 admin 403；单 run 事件全量
    计数（JSONL 一手账本），run 数上限 200。
    """
    from neurova.api.endpoints import console as console_api
    if not console_api._isAdminIdentity(current_user):
        raise HTTPException(status_code=403, detail="Forbidden")
    limit = max(1, min(int(limit or 50), 200))
    from neurova.core import agent_run_store as _ars
    from neurova.agent.swarm_event_log import readRunEvents

    rows = await asyncio.to_thread(
        lambda: _ars.get_agent_run_store().list_runs_for_audit(
            tenant_id=tenant_id, project_id=room_id, limit=limit))

    def _aggregate():
        out = []
        for row in rows:
            sid = str(row.get("subagent_id") or "")
            counts: Dict[str, int] = {}
            lineageSample: Dict[str, Any] = {}
            if sid:
                for evt in readRunEvents(sid):
                    etype = str(evt.get("type") or "")
                    counts[etype] = counts.get(etype, 0) + 1
                    lin = evt.get("lineage") or {}
                    if lin and not lineageSample:
                        lineageSample = {
                            k: lin.get(k)
                            for k in ("tenant_id", "room_id", "agent_path", "depth")
                            if k in lin
                        }
            out.append({
                "subagent_id": sid,
                "agent_id": row.get("agent_id"),
                "status": row.get("status"),
                "tenant_id": row.get("tenant_id") or "",
                "project_id": row.get("project_id") or "",
                "team_id": row.get("team_id") or "",
                "trace_id": row.get("trace_id") or "",
                "event_counts": counts,
                "lineage_sample": lineageSample,
            })
        return out

    runs = await asyncio.to_thread(_aggregate)
    return {"code": 0, "message": "success", "data": {"count": len(runs), "runs": runs}}


@router.get("/chat/runs/{parent_session_id}/candidates")
async def get_console_run_candidates(
    parent_session_id: str,
    request: Request,
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """候选板重放投影读面（P2-3，拍板 D-C）：按发起会话取全部子任务 run →
    逐 run 读 H-4 事件账本 → 折叠 candidate_* 事件重建候选板快照。

    内存候选板是进程内态（candidate_merge.py 自注不落盘），重启/跨进程后
    「在途候选还在不在、冲突裁决到哪」只有账本知道。本读面不落新表——账本仍是
    唯一持久层；鉴权与归属判定同 ``/chat/runs`` 读面（非管理员逐行过
    ``_check_session_ownership``，教义第 6 条同一谓词）。
    """
    from neurova.api.endpoints import console as console_api
    from neurova.agent.candidate_projection import projectCandidateBoard
    from neurova.agent.swarm_event_log import readRunEvents
    from neurova.core import agent_run_store as _ars

    if not _ars.run_gate_enabled():
        raise HTTPException(
            status_code=503,
            detail="run 台账已关闭（NEUROVA_RUN_GATE=off），无候选投影读面",
        )
    user_id = console_api._get_user_id(request, current_user)
    rows = await asyncio.to_thread(
        _ars.get_agent_run_store().list_subagent_runs, parent_session_id, limit)
    if not console_api._isAdminIdentity(current_user):
        for row in rows:
            console_api._check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)
    eventsByRun: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        sid = str(row.get("subagent_id") or "")
        if sid:
            eventsByRun[sid] = await asyncio.to_thread(readRunEvents, sid)
    snapshot = projectCandidateBoard(eventsByRun)
    return {
        "code": 0,
        "message": "success",
        "data": {"parent_session_id": parent_session_id, **snapshot},
    }


@router.get("/chat/runs/{parent_session_id}/graph")
async def get_console_run_graph(
    parent_session_id: str,
    request: Request,
    limit: int = Query(default=200, ge=1, le=500),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """蜂群协作拓扑图投影（P1-1，拍板 D-A：v2 全边集 spawn+依赖+审批+候选）。

    服务端只出投影、前端只做渲染（P2-4）：语义解析在 ``swarm_graph_projection``
    完成。事实源=agent_runs 台账 + H-4 事件账本 + 审批审计/ApprovalManager +
    P2-3 候选投影；本路由只做读面装配，不落新表、不写新账。鉴权与归属判定同
    ``/chat/runs`` 读面。
    """
    from neurova.api.endpoints import console as console_api
    from neurova.agent.candidate_projection import projectCandidateBoard
    from neurova.agent.swarm_event_log import readRunEvents
    from neurova.agent.swarm_graph_projection import buildSwarmGraph
    from neurova.core import agent_run_store as _ars

    if not _ars.run_gate_enabled():
        raise HTTPException(
            status_code=503,
            detail="run 台账已关闭（NEUROVA_RUN_GATE=off），无图投影读面",
        )
    user_id = console_api._get_user_id(request, current_user)
    rows = await asyncio.to_thread(
        _ars.get_agent_run_store().list_subagent_runs, parent_session_id, limit)
    if not console_api._isAdminIdentity(current_user):
        for row in rows:
            console_api._check_session_ownership({"user_id": row.get("user_id") or ""}, user_id)
    eventsByRun: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        sid = str(row.get("subagent_id") or "")
        if sid:
            eventsByRun[sid] = await asyncio.to_thread(readRunEvents, sid)
    graph = buildSwarmGraph(
        runRows=rows,
        eventsByRun=eventsByRun,
        memberProfiles=await asyncio.to_thread(console_api._graphMemberProfiles, rows),
        taskUnits=await asyncio.to_thread(console_api._graphTaskUnits, rows),
        approvals=await asyncio.to_thread(
            console_api._graphApprovalRecords, [str(r.get("subagent_id") or "") for r in rows]),
        candidateBoard=projectCandidateBoard(eventsByRun),
    )
    return {
        "code": 0,
        "message": "success",
        "data": {"parent_session_id": parent_session_id, **graph},
    }
