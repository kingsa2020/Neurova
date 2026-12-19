# -*- coding: utf-8 -*-
"""console 推送 WS 通道（批次 5 Phase 10：`websocket_console` 路由体迁出）。

迁出 `/ws/{client_id}` 的鉴权、连接登记、ping/chat/ack 消息循环与 finally
清理。路由装饰器仍在 `console.py`（薄包装），门面再导出保持直接调用与
测试 patch 缝不破；`_manager`/`get_agent_instance`/`defaultAgentId`/
`_agentAccessible`/`_establishRequestOwner` 经 `console` 模块惰性读取。
"""

from __future__ import annotations

import time
import uuid

from fastapi import WebSocketDisconnect

from neurova.core.logger import get_logger

logger = get_logger(__name__)


async def runConsoleWs(websocket, client_id: str, token: str = "", ticket: str = ""):
    from neurova.api.endpoints import console as consoleModule

    """WebSocket 连接，支持推送消息和双向通信。

    根因修复 2026-09-07：原实现直接 accept 无鉴权，未认证者可驱动 agent.chat。
    现要求 query ?ticket=<短时 WS ticket>（C8 残余，web 前端走 ticket）或旧客户端
    兼容的 ?token=<JWT>，校验失败关闭 4401。

    BUG AUDIT S-17 残余:
    - 连接键由服务端派生 f"{user}:{uuid4().hex[:8]}" —— 路径参数仅保留路由
      形状（前端兼容），不作为身份；否则客户端可指定他人 client_id 冒用条目。
    - try/finally 收口清理 —— 原仅 except WebSocketDisconnect，其他异常
      （如 receive_json 解析失败）时条目永久滞留 consoleModule._manager。
    """
    from neurova.api.auth import verify_access_token, verifyWsTicket

    if ticket:
        payload = verifyWsTicket(ticket, "console", client_id)
    else:
        payload = verify_access_token(token) if token else None
    if not payload:
        await websocket.close(code=4401)
        return
    # 同一条请求边界口径（§6-153 扫出的第二个命中点）：这条面也跑回合，身份却只停在
    # `conn_id` 的字符串里——不建立请求级属主，usage 就记 `"anonymous"`、按日配额不判、
    # `agent.chat` 之后落盘的会话也是空属主（对全员可见）。取数走 `_user_identity`
    # 那份单点，不在这里另推一遍 `sub` 的口径。
    from neurova.api.auth import _user_identity

    wsIdentity = _user_identity(payload)
    user_id = str(wsIdentity.get("user_id") or "")
    wsRole = str(wsIdentity.get("role") or "user")
    consoleModule._establishRequestOwner(user_id)
    conn_id = f"{payload.get('sub', 'unknown')}:{uuid.uuid4().hex[:8]}"
    await consoleModule._manager.connect(websocket, conn_id)
    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type", "message")

            if msg_type == "ping":
                await websocket.send_json({"type": "pong", "timestamp": time.time()})
            elif msg_type == "chat":
                message = data.get("message", "")
                ws_session_id = data.get("session_id") or str(uuid.uuid4())
                try:
                    # 会话复用属主复核：已有会话必须归当前身份（空属主归主管理员，
                    # 与 HTTP console 读/写面同源 _check_session_ownership）；新会话放行。
                    repo = consoleModule.get_session_repository()
                    findSession = getattr(repo, "find_session", None)
                    target = findSession(ws_session_id) if callable(findSession) else None
                    if target:
                        consoleModule._check_session_ownership(target, user_id)
                    agent = consoleModule.get_agent_instance()
                    if agent is None:
                        await websocket.send_json(
                            {"type": "error", "message": "Agent 未装配，对话服务暂不可用"}
                        )
                        continue
                    # P1-1：WS 腿固定吃"当前默认 agent"，而默认位可被 /agent/{id}/switch
                    # 改到他人私有 agent（P1-2 越权链）。无主/他人 agent 对非 admin 一律
                    # 拒——判据与 HTTP 聊天面同源，不再把无主默认 agent 供任意用户对话。
                    if not consoleModule._agentAccessible(consoleModule.defaultAgentId(), user_id, wsRole):
                        await websocket.send_json(
                            {"type": "error", "message": "无权使用该智能体（仅属主或管理员）"}
                        )
                        continue
                    # Bug V2-4 修复:不强制传 metadata={"history": []}。
                    # 原代码强制空历史,LLM 缺对话上下文,工具参数指代不清。
                    # 现在不传 metadata,让 agent.chat() 自行从 session 恢复历史。
                    reply = await agent.chat(
                        message,
                        session_id=ws_session_id,
                    )
                except Exception as e:
                    # 批 F2：agent 故障必须以 error 帧出去——吞成 Echo 与
                    # HTTP 面 2026-09-07 根治的是同一个病（WS 腿漏网）
                    await websocket.send_json(
                        {"type": "error", "message": f"chat failed: {e}"}
                    )
                    continue
                await websocket.send_json({"type": "chat_reply", "content": reply})
            else:
                await websocket.send_json({"type": "ack", "data": data})
    except WebSocketDisconnect as exc:
        logger.debug("console WS 连接断开 %s: %s", conn_id, exc)
    finally:
        consoleModule._manager.disconnect(conn_id)


async def listPushMessages(request, since: float, current_user):
    """获取推送消息（轮询方式）——实现自 console.py 迁出（Phase 11）。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    messages = consoleModule._manager.get_messages(user_id, since)
    return {
        "code": 0,
        "message": "success",
        "data": {"messages": messages, "total": len(messages)},
    }


async def postPushMessage(body, request, current_user):
    """发送推送消息（管理员广播）——实现自 console.py 迁出（Phase 11）。"""
    from neurova.api.endpoints import console as consoleModule

    user_id = consoleModule._get_user_id(request, current_user)
    message = {
        "type": "push",
        "content": body.get("content", ""),
        "sender": user_id,
        "timestamp": time.time(),
    }
    await consoleModule._manager.broadcast(message)
    consoleModule._manager.store_message(user_id, message)
    return {"code": 0, "message": "Push sent"}
