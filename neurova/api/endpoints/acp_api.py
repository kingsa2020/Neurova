"""
ACP 消息协议 API — Agent 间标准消息通信端点

提供：
- GET  /agents            列出已注册到 ACP 的 Agent
- POST /agents/register   把运行时 Agent 注册到 ACP
- POST /send              同步派发消息（fire-and-forget）
- POST /request           请求-响应（等待接收方 TASK_RESULT）
- POST /teams/orchestrate AgentTeam 多角色步骤编排
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
from neurova.api import agent_access
from neurova.api.auth import get_current_user, Depends
from neurova.api.agent_access import requireAgentOwner
from pydantic import BaseModel

from neurova.core.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(dependencies=[Depends(get_current_user)],)


def _identity(current_user: Any) -> tuple:
    identity = current_user if isinstance(current_user, Mapping) else {}
    return str(identity.get("user_id") or ""), str(identity.get("role") or "user")


def _isAdmin(current_user: Any) -> bool:
    return _identity(current_user)[1] == "admin"


def _canAccessAgent(agent_id: str, current_user: Any) -> bool:
    uid, role = _identity(current_user)
    return agent_access.can_access_agent(uid, role, agent_access.agentOwnerById(agent_id))


def _resolveSenderId(requested: str, current_user: Any) -> str:
    """发送方身份由服务端裁定：admin 可用任意 agent/system；非 admin 只能用
    自己的 agent，缺省/system 回落为 `user:<uid>`，禁止伪造 system/他人身份。"""
    uid, role = _identity(current_user)
    requested_s = str(requested or "").strip()
    if role == "admin":
        return requested_s or "system"
    if not requested_s or requested_s == "system":
        if not uid:
            raise HTTPException(status_code=403, detail="无法识别 ACP 发送方身份")
        return f"user:{uid}"
    requireAgentOwner(requested_s, current_user, action="以该智能体身份发送 ACP 消息")
    return requested_s


def _accessibleAgentIds(current_user: Any) -> List[str]:
    ids = set()
    try:
        from neurova.api.endpoints import get_app_state

        state = get_app_state() or {}
        ids.update((state.get("agents") or {}).keys())
    except Exception:  # noqa: BLE001 - 状态面不可用仍按运行中枢清单过滤
        pass
    try:
        from neurova.agent.protocols.acp_runtime import get_acp_runtime

        ids.update(get_acp_runtime().list_agents())
    except Exception:  # noqa: BLE001 - 中枢不可用时按已取到的集合过滤
        pass
    uid, role = _identity(current_user)
    return sorted(
        aid for aid in ids
        if agent_access.can_access_agent(uid, role, agent_access.agentOwnerById(aid))
    )


class ACPRegisterRequest(BaseModel):
    """Agent 注册请求"""

    agent_ids: Optional[List[str]] = None  # None 注册全部运行时 Agent


class ACPSendRequest(BaseModel):
    """消息派发请求"""

    sender_id: str = "system"
    receiver_id: str
    action: str = "chat"
    params: Dict[str, Any] = {}
    data: Dict[str, Any] = {}


class ACPRequestMessage(ACPSendRequest):
    """请求-响应消息（额外等待超时）"""

    timeout: float = 30.0


class TeamMemberSpec(BaseModel):
    """编排团队成员（agent 与角色绑定）"""

    agent_id: str
    role: str = "participant"  # coordinator/author/reviewer/...


class TeamOrchestrateRequest(BaseModel):
    """AgentTeam 多角色编排请求"""

    goal: str
    steps: List[Dict[str, Any]]  # [{"role": "author", "action": "chat", "params": {"task": "..."}}]
    members: Optional[List[TeamMemberSpec]] = None  # 不传则用已注册 Agent（role=participant）
    step_timeout: float = 30.0


class SupervisorTaskSpec(BaseModel):
    """Supervisor 子任务：task_id 为幂等键，不传则服务端生成。"""

    task_id: str = ""
    role: str = "retrieve"
    worker_id: str = ""
    payload: Dict[str, Any] = {}
    deadline: float = 30.0
    max_retries: int = 1


class SupervisorDispatchRequest(BaseModel):
    """Supervisor 扇出请求：workers 与任务一一对应（不足时轮转）。"""

    tasks: List[SupervisorTaskSpec]
    workers: Optional[List[str]] = None
    aggregate: bool = True
    trace_id: str = ""


@router.get("/agents")
async def list_acp_agents(current_user: Dict[str, Any] = Depends(get_current_user)):
    """列出当前用户可访问的已注册 ACP Agent"""
    from neurova.agent.protocols.acp_runtime import get_acp_runtime

    runtime = get_acp_runtime()
    agents = runtime.list_agents()
    if not _isAdmin(current_user):
        agents = [aid for aid in agents if _canAccessAgent(aid, current_user)]
    return {"agents": agents, "stats": runtime.get_stats()}


@router.post("/agents/register")
async def register_acp_agents(
    request: ACPRegisterRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """把运行时 Agent 注册到 ACP 消息中枢（非 admin 仅能注册自己的 Agent）"""
    from neurova.agent.protocols.agent_adapter import register_runtime_agents

    if _isAdmin(current_user):
        requestedIds = request.agent_ids
    elif request.agent_ids is None:
        requestedIds = _accessibleAgentIds(current_user)
    else:
        for aid in request.agent_ids:
            requireAgentOwner(aid, current_user, action="注册 ACP 智能体")
        requestedIds = list(request.agent_ids)
    try:
        result = register_runtime_agents(requestedIds)
        return {"code": 0, "message": "success", "data": result}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"ACP 注册失败: {str(e)}")


@router.post("/send")
async def acp_send(
    request: ACPSendRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """同步派发 ACP 消息（fire-and-forget）"""
    from neurova.agent.protocols.acp_runtime import get_acp_runtime
    from neurova.agent.protocols.message_protocol import AgentMessage, MessageType

    requireAgentOwner(request.receiver_id, current_user, action="向智能体发送 ACP 消息")
    senderId = _resolveSenderId(request.sender_id, current_user)
    runtime = get_acp_runtime()
    if request.receiver_id not in runtime.list_agents():
        raise HTTPException(status_code=404, detail=f"接收方未注册: {request.receiver_id}")

    message = AgentMessage(
        type=MessageType.TASK_ASSIGNMENT,
        sender_id=senderId,
        receiver_id=request.receiver_id,
        action=request.action,
        params=request.params,
        data=request.data,
    )
    delivery = runtime.send(message)
    return {
        "code": 0,
        "message": "sent",
        "data": {
            "message_id": delivery.message_id,
            "status": delivery.status.value if hasattr(delivery.status, "value") else str(delivery.status),
        },
    }


@router.post("/request")
async def acp_request(
    request: ACPRequestMessage,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """请求-响应：等待接收方返回 TASK_RESULT"""
    from neurova.agent.protocols.acp_runtime import get_acp_runtime
    from neurova.agent.protocols.message_protocol import AgentMessage, MessageType

    requireAgentOwner(request.receiver_id, current_user, action="向智能体发送 ACP 请求")
    senderId = _resolveSenderId(request.sender_id, current_user)
    runtime = get_acp_runtime()
    if request.receiver_id not in runtime.list_agents():
        raise HTTPException(status_code=404, detail=f"接收方未注册: {request.receiver_id}")

    message = AgentMessage(
        type=MessageType.TASK_ASSIGNMENT,
        sender_id=senderId,
        receiver_id=request.receiver_id,
        action=request.action,
        params=request.params,
        data=request.data,
    )
    reply = await runtime.request(message, timeout=request.timeout)
    if reply is None:
        raise HTTPException(status_code=504, detail=f"等待响应超时（{request.timeout}s）")

    return {
        "code": 0,
        "message": "success",
        "data": {
            "message_id": reply.message_id,
            "sender": reply.sender_id,
            "action": reply.action,
            "result": reply.data,
        },
    }


@router.post("/teams/orchestrate")
async def acp_team_orchestrate(
    request: TeamOrchestrateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """AgentTeam 多角色步骤编排

    steps 每步: {"role": "author|reviewer|coordinator|...", "action": "chat",
                 "params": {"task": "该步骤的任务描述"}}
    角色需已通过 /agents/register 注册（角色→成员映射由 AgentTeam 管理）。
    非 admin 仅能编排自己名下的 Agent。
    """
    from neurova.agent.protocols.acp_runtime import get_acp_runtime
    from neurova.agent.team import AgentTeam
    from neurova.api.endpoints import get_agent_instance

    runtime = get_acp_runtime()
    team = AgentTeam(runtime=runtime)

    # 成员构建：优先用请求指定的 agent→role 映射，否则用可访问的已注册 Agent
    if request.members:
        for member in request.members:
            requireAgentOwner(member.agent_id, current_user, action="编排智能体团队")
        member_specs = [(m.agent_id, m.role) for m in request.members]
    else:
        registered = runtime.list_agents()
        if not _isAdmin(current_user):
            registered = [aid for aid in registered if _canAccessAgent(aid, current_user)]
        member_specs = [(aid, "participant") for aid in registered]

    for agent_id, role in member_specs:
        agent = get_agent_instance(agent_id)
        if agent is None:
            continue
        try:
            from neurova.agent.templates.collaboration_template import AgentRole

            role_enum = AgentRole(role)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"未知角色: {role}")
        team.add_member(agent_id, role_enum, _wrap_handler(agent))

    if not team.list_members():
        raise HTTPException(status_code=400, detail="团队成员为空：请先注册 Agent 到 ACP")

    try:
        orchestration = await team.orchestrate(request.goal, request.steps, step_timeout=request.step_timeout)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"编排失败: {str(e)}")

    return {
        "code": 0,
        "message": "success",
        "data": {
            "trace_id": getattr(orchestration, "trace_id", None),
            "steps": [
                {
                    "role": getattr(s, "role", None) and getattr(s.role, "value", str(s.role)),
                    "agent_id": getattr(s, "agent_id", ""),
                    "success": getattr(s, "success", False),
                    "result": getattr(s, "result", None),
                    "error": getattr(s, "error", None),
                    "duration": getattr(s, "duration", 0.0),
                }
                for s in getattr(orchestration, "steps", [])
            ],
        },
    }


def _wrap_handler(agent: Any):
    """复用 agent_adapter 的消息处理器"""
    from neurova.agent.protocols.agent_adapter import make_agent_handler

    return make_agent_handler(agent)


@router.post("/supervisor/dispatch")
async def supervisor_dispatch(
    request: SupervisorDispatchRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Supervisor 扇出到已注册 Worker，失败隔离 + 重试 + RRF 聚合。

    Worker 需先通过 /agents/register 注册；请求里给了 workers 时会先补注册
    运行时 Agent。任务相互独立，单个失败只落该任务的 error。
    非 admin 只能调度自己名下的 Worker（显式 workers 与任务 worker_id 都要过门）。
    """
    if not request.tasks:
        raise HTTPException(status_code=400, detail="tasks 不能为空")

    workerIds = set(request.workers or [])
    for taskSpec in request.tasks:
        if taskSpec.worker_id:
            workerIds.add(taskSpec.worker_id)
    for workerId in sorted(workerIds):
        requireAgentOwner(workerId, current_user, action="调度智能体 Worker")

    import uuid

    from neurova.agent.protocols.acp_runtime import get_acp_runtime
    from neurova.agent.supervisor import (
        InProcessWorkerBus,
        SupervisorOrchestrator,
        SupervisorTask,
        buildWorkerBus,
        get_supervisor_ledger,
    )

    runtime = get_acp_runtime()
    bus = buildWorkerBus(runtime=runtime)
    if request.workers and isinstance(bus, InProcessWorkerBus):
        from neurova.agent.protocols.agent_adapter import register_runtime_agents

        try:
            register_runtime_agents(request.workers)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"Worker 注册失败: {str(e)}")

    tasks = [
        SupervisorTask(
            task_id=t.task_id or "task-%s" % uuid.uuid4().hex[:12],
            role=t.role,
            payload=dict(t.payload or {}),
            worker_id=t.worker_id,
            deadline=float(t.deadline),
            max_retries=int(t.max_retries),
        )
        for t in request.tasks
    ]
    orchestrator = SupervisorOrchestrator(
        bus, ledger=get_supervisor_ledger()
    )
    report = await orchestrator.dispatch(
        tasks,
        workers=request.workers or [],
        aggregate=request.aggregate,
        traceId=request.trace_id,
    )
    return {"code": 0, "message": "success", "data": report}
