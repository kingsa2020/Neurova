# -*- coding: utf-8 -*-
"""P0-1：记忆代理 HTTP 面（OpenAI Chat Completions / Anthropic Messages）。

设计要点：
- 身份只认鉴权依赖 `get_proxy_caller` 的服务端身份（JWT 或 API 密钥），路径
  `agent_id` 须通过 Agent 属主门；body 内 user/tenant 字段一律忽略。
- 请求前按最后一条 user 文本走既有 `memory_manager.recall`（带请求作用域）+
  P0-2 Agent Loadout，渲染成有界、边界转义的 `<relevant-memories>` 块并注入
  system；不新建第二套记忆读面。
- 响应按入站协议回写；流式分片边收边转发 SSE，结束后把本轮 user/assistant
  文本经既有 `memory_manager.remember`（准入闸包装）落库，不绕治理链。
- 模型调用复用 `multi_model_client` 的 provider 路由/重试/配额/成本记账；
  不直接裸连上游，也不暴露 `/direct` 类无鉴权旁路。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from neurova.api.agent_access import agentOwnerById
from neurova.api.auth import get_proxy_caller
from neurova.core.identity_context import set_request_user_id
from neurova.core.logger import get_logger
from neurova.memory_proxy import (
    PROXY_MAX_INJECT_CHARS,
    PROXY_MAX_MEMORY_CHARS,
    PROXY_MAX_MEMORY_ITEMS,
    ProxyRequestError,
    anthropicClientArgs,
    anthropicResponseBody,
    extractAnthropicUserText,
    extractOpenAIUserText,
    injectAnthropicSystemMemory,
    injectOpenAISystemMemory,
    openAIClientArgs,
    openAIResponseBody,
    proxyErrorBody,
    renderProxyMemoryBlock,
)

logger = get_logger(__name__)

router = APIRouter(prefix="/memory-proxy", tags=["memory-proxy"])

_SESSION_HEADER = "x-neurova-session-id"
_SESSION_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_REQUEST_ID_HEADER = "x-request-id"
_CAPTURE_TEXT_LIMIT = 4000
_STOP_REASON_MAP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
}


# ── 可替换的装配点（单测 monkeypatch；生产走真实实现） ─────────────

def getProxyAgent(agentId: str):
    """按 agent_id 取运行实例（单源 get_agent_instance）。"""
    from neurova.api.endpoints import get_agent_instance

    return get_agent_instance(agentId)


def getProxyLlmClient():
    """平台多模型客户端（provider 路由/重试/配额/成本记账复用同一实例）。"""
    from neurova.llm.multi_model_client import get_multi_model_client

    return get_multi_model_client()


def _safeSessionId(request: Request, agentId: str, userId: str) -> str:
    raw = str(request.headers.get(_SESSION_HEADER) or request.headers.get("x-session-id") or "").strip()
    if raw and _SESSION_RE.match(raw):
        return raw
    return f"proxy:{agentId}:{userId}"


def _safeRequestId(request: Request) -> str:
    raw = str(request.headers.get(_REQUEST_ID_HEADER) or "").strip()
    if raw and _SESSION_RE.match(raw):
        return raw
    return f"mpx_{uuid.uuid4().hex[:16]}"


def _buildCallContext(request: Request, caller: Dict[str, Any], agentId: str, protocol: str) -> Dict[str, Any]:
    userId = str(caller.get("user_id") or "").strip()
    return {
        "agent_id": str(agentId or ""),
        "user_id": userId,
        "neuser_id": str(caller.get("neuser_id") or userId),
        "tenant_id": str(caller.get("tenant_id") or "default"),
        "role": str(caller.get("role") or "user"),
        "session_id": _safeSessionId(request, agentId, userId),
        "request_id": _safeRequestId(request),
        "protocol": protocol,
        "auth_source": str(caller.get("auth_source") or ""),
    }


def _bindRequestContext(ctx: Dict[str, Any]) -> None:
    set_request_user_id(ctx["user_id"])
    try:
        from neurova.models.cost_tracking import set_llm_cost_context

        set_llm_cost_context(
            agent_id=ctx["agent_id"],
            session_id=ctx["session_id"],
            turn_id=ctx["request_id"],
        )
    except Exception as exc:  # noqa: BLE001 - 记账归属增强面；失败必须留痕
        logger.warning("记忆代理成本上下文设置失败（请求继续，%s）", type(exc).__name__)


def _fail(protocol: str, statusCode: int, message: str, requestId: str = "") -> JSONResponse:
    headers = {"X-Request-Id": requestId} if requestId else None
    return JSONResponse(
        status_code=statusCode,
        content=proxyErrorBody(protocol, str(message), statusCode),
        headers=headers,
    )


def _authorizeProxyCall(agentId: str, caller: Dict[str, Any], protocol: str, requestId: str):
    """返回 (agent, None) 或 (None, 协议错误响应)。身份/属主门全部服务端派生。

    APIKey 作用域、绑定 agent 与属主门统一委托 AccessPolicy（R3/R6）；错误文案在本适配层
    按 reasonCode 映射回既有 403 文案（顺序保持：密钥门先于 agent 404，属主门后置）。
    """
    from neurova.security.access_policy import (
        AccessAction,
        AccessContext,
        AgentResource,
        PrincipalKind,
        decideAccess,
    )
    from neurova.security.principal_resolver import principalFromIdentity

    principal = principalFromIdentity(caller)
    context = AccessContext()
    if principal.kind is PrincipalKind.API_KEY:
        # R3 在 R6 之前执行：owner 置空即可只探测密钥作用域/绑定错误，不动 agent 404 顺序
        pre = decideAccess(
            action=AccessAction.USE_AGENT,
            principal=principal,
            resource=AgentResource(
                tenantId=principal.tenantId, agentId=agentId, ownerUserId=None, deptRootId=None,
            ),
            context=context,
        )
        if "API_KEY_SCOPE_DENIED" in pre.reasonCodes:
            return None, _fail(protocol, 403, "该 API 密钥没有 write 权限", requestId)
        if "API_KEY_AGENT_MISMATCH" in pre.reasonCodes:
            return None, _fail(protocol, 403, "该 API 密钥未绑定到此 Agent", requestId)
    agent = getProxyAgent(agentId)
    if agent is None:
        return None, _fail(protocol, 404, f"Agent '{agentId}' not found", requestId)
    owner = agentOwnerById(agentId)
    if not owner:
        cfg = getattr(agent, "config", None)
        owner = getattr(cfg, "owner_user_id", None) if cfg is not None else None
    decision = decideAccess(
        action=AccessAction.USE_AGENT,
        principal=principal,
        resource=AgentResource(
            tenantId=principal.tenantId, agentId=agentId, ownerUserId=owner, deptRootId=None,
        ),
        context=context,
    )
    if not decision.allowed:
        if "API_KEY_SCOPE_DENIED" in decision.reasonCodes:
            return None, _fail(protocol, 403, "该 API 密钥没有 write 权限", requestId)
        if "API_KEY_AGENT_MISMATCH" in decision.reasonCodes:
            return None, _fail(protocol, 403, "该 API 密钥未绑定到此 Agent", requestId)
        return None, _fail(protocol, 403, "无权访问该 Agent", requestId)
    return agent, None


def collectProxyMemoryContext(agent: Any, ctx: Dict[str, Any], query: str) -> Tuple[str, List[str]]:
    """召回本轮相关记忆（+ Agent Loadout），返回 (有界注入块, 被注入的记忆 id 列表)。"""
    text = str(query or "").strip()
    if not text:
        return "", []
    memoryManager = getattr(agent, "memory_manager", None)
    memories: List[Any] = []
    if memoryManager is not None:
        try:
            scope = memoryManager.request_scope(
                neuser_id=ctx["neuser_id"], user_id=ctx["user_id"], tenantId=ctx["tenant_id"],
            )
            with scope:
                recalled = memoryManager.recall(query=text, limit=PROXY_MAX_MEMORY_ITEMS)
            memories = [
                item.to_dict() if hasattr(item, "to_dict") and not isinstance(item, dict) else item
                for item in (recalled or [])
            ]
        except Exception as exc:  # noqa: BLE001 - 记忆引用增强面失败不拦主链，但留痕
            logger.warning("记忆代理召回失败（本轮不注入记忆，%s）", type(exc).__name__)
            memories = []
    loadoutBlocks: List[str] = []
    try:
        from neurova.core.memory_asset_store import resolveLoadoutBlocksForTurn

        loadoutBlocks = resolveLoadoutBlocksForTurn(
            str(ctx.get("agent_id") or ""),
            str(ctx.get("user_id") or ""),
            str(ctx.get("tenant_id") or "default"),
            role=str(ctx.get("role") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - 资产装配尚未启用/失败不拦主链，但留痕
        logger.debug("记忆代理 Agent Loadout 未注入（%s）", type(exc).__name__)
    return renderProxyMemoryBlock(
        memories,
        extraBlocks=loadoutBlocks,
        maxChars=PROXY_MAX_INJECT_CHARS,
        maxPerMemory=PROXY_MAX_MEMORY_CHARS,
        maxMemories=PROXY_MAX_MEMORY_ITEMS,
    )


def _clipText(value: Any, limit: int = _CAPTURE_TEXT_LIMIT) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "…[截断]"


def captureProxyTurn(
    agent: Any,
    ctx: Dict[str, Any],
    userText: str,
    assistantText: str,
    model: str,
) -> bool:
    """把本轮对话经既有 remember 写入口（准入闸已包层）落库；失败留痕返回 False。"""
    userClipped = _clipText(userText)
    assistantClipped = _clipText(assistantText)
    if not userClipped and not assistantClipped:
        return False
    memoryManager = getattr(agent, "memory_manager", None)
    if memoryManager is None:
        logger.warning("记忆代理落库跳过：agent %s 无 memory_manager", ctx.get("agent_id"))
        return False
    try:
        scope = memoryManager.request_scope(
            neuser_id=ctx["neuser_id"], user_id=ctx["user_id"], tenantId=ctx["tenant_id"],
        )
        with scope:
            baseMeta = {
                "session_id": ctx["session_id"],
                "source": "memory_proxy",
                "protocol": ctx["protocol"],
                "model": str(model or ""),
                "request_id": ctx["request_id"],
            }
            if userClipped:
                memoryManager.remember(
                    content=f"用户: {userClipped}",
                    memory_type="episodic",
                    category="conversation",
                    metadata={**baseMeta, "sender_type": "user"},
                    origin="owner",
                )
            if assistantClipped:
                memoryManager.remember(
                    content=f"助手: {assistantClipped}",
                    memory_type="episodic",
                    category="conversation",
                    metadata={**baseMeta, "sender_type": "agent"},
                    origin="agent",
                )
        return True
    except Exception as exc:  # noqa: BLE001 - 响应已产出；落库失败必须留痕但不吞成成功
        logger.warning("记忆代理落库失败（本轮未写入，%s）", type(exc).__name__)
        return False


# ── 分片读取辅助 ─────────────────────────────────────────────────

def _chunkField(chunk: Any, key: str, default: Any = None) -> Any:
    if isinstance(chunk, dict):
        return chunk.get(key, default)
    return getattr(chunk, key, default)


def _chunkUsage(chunk: Any) -> Dict[str, int]:
    usage = _chunkField(chunk, "usage")
    if not usage:
        return {}
    if isinstance(usage, dict):
        prompt = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        completion = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        total = int(usage.get("total_tokens", 0) or (prompt + completion))
        return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}
    prompt = int(getattr(usage, "prompt_tokens", 0) or getattr(usage, "input_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or getattr(usage, "output_tokens", 0) or 0)
    total = int(getattr(usage, "total_tokens", 0) or (prompt + completion))
    return {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": total}


def _sseEvent(event: str, payload: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _openAIChunk(chunkId: str, created: int, model: str, delta: Dict[str, Any],
                 finishReason: Optional[str] = None, usage: Optional[Dict[str, int]] = None) -> str:
    payload: Dict[str, Any] = {
        "id": chunkId,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finishReason}],
    }
    if usage:
        payload["usage"] = usage
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def _streamOpenAI(
    client: Any,
    args: Dict[str, Any],
    agent: Any,
    ctx: Dict[str, Any],
    userText: str,
    requestId: str,
) -> AsyncIterator[str]:
    chunkId = f"chatcmpl-{uuid.uuid4().hex}"
    created = int(time.time())
    model = str(args.get("model") or "memory-proxy")
    accumulated: List[str] = []
    finishSent = False
    try:
        callKwargs = {k: v for k, v in args.items() if k != "messages"}
        async for chunk in client.chat_stream(args["messages"], **callKwargs):
            if isinstance(chunk, dict) and chunk.get("error"):
                logger.warning("记忆代理流式上游返回错误（细节不回显）")
                yield _openAIChunk(chunkId, created, model, {"content": ""},
                                   finishReason="stop")
                yield f"data: {json.dumps(proxyErrorBody('openai', str(chunk.get('error')), 502), ensure_ascii=False)}\n\n"
                finishSent = True
                return
            if isinstance(chunk, dict) and chunk.get("retry_status"):
                continue
            content = str(_chunkField(chunk, "content", "") or "")
            reasoning = _chunkField(chunk, "reasoning_content", None)
            toolCalls = _chunkField(chunk, "tool_calls", None)
            finishReason = _chunkField(chunk, "finish_reason", None)
            usage = _chunkUsage(chunk)
            if not content and not reasoning and not toolCalls and not finishReason and not usage:
                continue
            if _chunkField(chunk, "model", None):
                model = str(_chunkField(chunk, "model"))
            delta: Dict[str, Any] = {}
            if content:
                accumulated.append(content)
                delta["content"] = content
            if reasoning:
                delta["reasoning_content"] = str(reasoning)
            if toolCalls:
                delta["tool_calls"] = toolCalls
            if delta or finishReason or usage:
                if finishReason:
                    finishSent = True
                yield _openAIChunk(chunkId, created, model, delta,
                                   finishReason=finishReason, usage=usage or None)
        if not finishSent:
            yield _openAIChunk(chunkId, created, model, {}, finishReason="stop")
        yield "data: [DONE]\n\n"
    except Exception as exc:  # noqa: BLE001 - 流已悬起；显式写协议错误事件并留痕
        logger.warning("记忆代理 OpenAI 流式失败（%s）", type(exc).__name__)
        yield f"data: {json.dumps(proxyErrorBody('openai', str(exc), 502), ensure_ascii=False)}\n\n"
        return
    assistantText = "".join(accumulated)
    if userText or assistantText:
        try:
            await asyncio.to_thread(captureProxyTurn, agent, ctx, userText, assistantText, model)
        except Exception as exc:  # noqa: BLE001 - 落库失败不影响已发送响应，留痕
            logger.warning("记忆代理流式落库失败（%s）", type(exc).__name__)


async def _streamAnthropic(
    client: Any,
    args: Dict[str, Any],
    agent: Any,
    ctx: Dict[str, Any],
    userText: str,
    requestId: str,
) -> AsyncIterator[str]:
    messageId = f"msg_{uuid.uuid4().hex}"
    model = str(args.get("model") or "memory-proxy")
    accumulated: List[str] = []
    toolCalls: List[Dict[str, Any]] = []
    textBlockOpen = False
    finishReason: Optional[str] = None
    outputTokens = 0
    yield _sseEvent("message_start", {
        "type": "message_start",
        "message": {
            "id": messageId, "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        },
    })
    try:
        callKwargs = {k: v for k, v in args.items() if k != "messages"}
        async for chunk in client.chat_stream(args["messages"], **callKwargs):
            if isinstance(chunk, dict) and chunk.get("error"):
                logger.warning("记忆代理 Anthropic 流式上游返回错误（细节不回显）")
                yield _sseEvent("error", {
                    "type": "error",
                    "error": {"type": "api_error", "message": str(chunk.get("error"))},
                })
                return
            if isinstance(chunk, dict) and chunk.get("retry_status"):
                continue
            content = str(_chunkField(chunk, "content", "") or "")
            toolDelta = _chunkField(chunk, "tool_calls", None)
            chunkFinish = _chunkField(chunk, "finish_reason", None)
            usage = _chunkUsage(chunk)
            if usage:
                outputTokens = usage.get("completion_tokens", outputTokens)
            if content:
                if not textBlockOpen:
                    textBlockOpen = True
                    yield _sseEvent("content_block_start", {
                        "type": "content_block_start", "index": 0,
                        "content_block": {"type": "text", "text": ""},
                    })
                accumulated.append(content)
                yield _sseEvent("content_block_delta", {
                    "type": "content_block_delta", "index": 0,
                    "delta": {"type": "text_delta", "text": content},
                })
            if toolDelta:
                if isinstance(toolDelta, list):
                    toolCalls.extend(x for x in toolDelta if isinstance(x, dict))
                elif isinstance(toolDelta, dict):
                    toolCalls.append(toolDelta)
            if chunkFinish:
                finishReason = str(chunkFinish)
    except Exception as exc:  # noqa: BLE001 - 显式错误事件 + 留痕
        logger.warning("记忆代理 Anthropic 流式失败（%s）", type(exc).__name__)
        yield _sseEvent("error", {
            "type": "error",
            "error": {"type": "api_error", "message": str(exc)},
        })
        return
    if textBlockOpen:
        yield _sseEvent("content_block_stop", {"type": "content_block_stop", "index": 0})
    for offset, call in enumerate(toolCalls):
        index = offset + 1
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(fn.get("name") or call.get("name") or "")
        rawArgs = fn.get("arguments", call.get("arguments", "{}"))
        if not isinstance(rawArgs, str):
            rawArgs = json.dumps(rawArgs, ensure_ascii=False)
        toolId = str(call.get("id") or f"toolu_{uuid.uuid4().hex[:12]}")
        yield _sseEvent("content_block_start", {
            "type": "content_block_start", "index": index,
            "content_block": {"type": "tool_use", "id": toolId, "name": name, "input": {}},
        })
        yield _sseEvent("content_block_delta", {
            "type": "content_block_delta", "index": index,
            "delta": {"type": "input_json_delta", "partial_json": rawArgs},
        })
        yield _sseEvent("content_block_stop", {"type": "content_block_stop", "index": index})
    if not textBlockOpen and not toolCalls:
        yield _sseEvent("content_block_start", {
            "type": "content_block_start", "index": 0,
            "content_block": {"type": "text", "text": ""},
        })
        yield _sseEvent("content_block_stop", {"type": "content_block_stop", "index": 0})
    stopReason = _STOP_REASON_MAP.get(str(finishReason or ""), None)
    if stopReason is None:
        stopReason = "tool_use" if toolCalls else "end_turn"
    yield _sseEvent("message_delta", {
        "type": "message_delta",
        "delta": {"stop_reason": stopReason, "stop_sequence": None},
        "usage": {"output_tokens": outputTokens},
    })
    yield _sseEvent("message_stop", {"type": "message_stop"})
    assistantText = "".join(accumulated)
    if userText or assistantText:
        try:
            await asyncio.to_thread(captureProxyTurn, agent, ctx, userText, assistantText, model)
        except Exception as exc:  # noqa: BLE001 - 落库失败留痕，不影响已发流
            logger.warning("记忆代理流式落库失败（%s）", type(exc).__name__)


# ── 端点 ─────────────────────────────────────────────────────────

@router.post("/{agent_id}/v1/chat/completions", summary="OpenAI 兼容记忆代理")
async def proxyOpenAIChatCompletions(
    agent_id: str,
    request: Request,
    body: Dict[str, Any] = Body(...),
    caller: Dict[str, Any] = Depends(get_proxy_caller),
):
    protocol = "openai"
    ctx = _buildCallContext(request, caller, agent_id, protocol)
    _bindRequestContext(ctx)
    agent, denied = _authorizeProxyCall(agent_id, caller, protocol, ctx["request_id"])
    if denied is not None:
        return denied
    try:
        args = openAIClientArgs(body)
    except ProxyRequestError as exc:
        return _fail(protocol, 400, str(exc), ctx["request_id"])
    query = extractOpenAIUserText(body)
    if query:
        block, _ids = collectProxyMemoryContext(agent, ctx, query)
        if block:
            try:
                injected = injectOpenAISystemMemory(body, block)
                args = openAIClientArgs(injected)
            except ProxyRequestError as exc:
                return _fail(protocol, 400, str(exc), ctx["request_id"])
    client = getProxyLlmClient()
    requestedModel = str(args.get("model") or "")
    callKwargs = {k: v for k, v in args.items() if k != "messages"}
    if bool(body.get("stream")):
        stream = _streamOpenAI(client, args, agent, ctx, query, ctx["request_id"])
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Request-Id": ctx["request_id"],
                "X-Accel-Buffering": "no",
            },
        )
    try:
        result = await client.chat(args["messages"], **callKwargs)
    except Exception as exc:  # noqa: BLE001 - 上游故障显式 502 + 协议信封
        logger.warning("记忆代理 OpenAI 调用失败（%s）", type(exc).__name__)
        return _fail(protocol, 502, "上游服务调用失败", ctx["request_id"])
    if not isinstance(result, dict) or not result.get("success"):
        message = result.get("error") if isinstance(result, dict) else "上游未返回结果"
        return _fail(protocol, 502, str(message or "上游调用失败"), ctx["request_id"])
    response = result.get("response")
    if response is None:
        return _fail(protocol, 502, "上游未返回响应", ctx["request_id"])
    payload = openAIResponseBody(response, requestedModel)
    try:
        await asyncio.to_thread(
            captureProxyTurn, agent, ctx, query,
            str(getattr(response, "content", "") or ""), payload.get("model", ""),
        )
    except Exception as exc:  # noqa: BLE001 - 落库失败留痕，响应已生成
        logger.warning("记忆代理落库失败（%s）", type(exc).__name__)
    return JSONResponse(content=payload, headers={"X-Request-Id": ctx["request_id"]})


@router.post("/{agent_id}/v1/messages", summary="Anthropic 兼容记忆代理")
async def proxyAnthropicMessages(
    agent_id: str,
    request: Request,
    body: Dict[str, Any] = Body(...),
    caller: Dict[str, Any] = Depends(get_proxy_caller),
):
    protocol = "anthropic"
    ctx = _buildCallContext(request, caller, agent_id, protocol)
    _bindRequestContext(ctx)
    agent, denied = _authorizeProxyCall(agent_id, caller, protocol, ctx["request_id"])
    if denied is not None:
        return denied
    try:
        args = anthropicClientArgs(body)
    except ProxyRequestError as exc:
        return _fail(protocol, 400, str(exc), ctx["request_id"])
    query = extractAnthropicUserText(body)
    if query:
        block, _ids = collectProxyMemoryContext(agent, ctx, query)
        if block:
            try:
                injected = injectAnthropicSystemMemory(body, block)
                args = anthropicClientArgs(injected)
            except ProxyRequestError as exc:
                return _fail(protocol, 400, str(exc), ctx["request_id"])
    client = getProxyLlmClient()
    requestedModel = str(args.get("model") or "")
    callKwargs = {k: v for k, v in args.items() if k != "messages"}
    if bool(body.get("stream")):
        stream = _streamAnthropic(client, args, agent, ctx, query, ctx["request_id"])
        return StreamingResponse(
            stream,
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Request-Id": ctx["request_id"],
                "X-Accel-Buffering": "no",
            },
        )
    try:
        result = await client.chat(args["messages"], **callKwargs)
    except Exception as exc:  # noqa: BLE001 - 上游故障显式 502 + 协议信封
        logger.warning("记忆代理 Anthropic 调用失败（%s）", type(exc).__name__)
        return _fail(protocol, 502, "上游服务调用失败", ctx["request_id"])
    if not isinstance(result, dict) or not result.get("success"):
        message = result.get("error") if isinstance(result, dict) else "上游未返回结果"
        return _fail(protocol, 502, str(message or "上游调用失败"), ctx["request_id"])
    response = result.get("response")
    if response is None:
        return _fail(protocol, 502, "上游未返回响应", ctx["request_id"])
    payload = anthropicResponseBody(response, requestedModel)
    try:
        await asyncio.to_thread(
            captureProxyTurn, agent, ctx, query,
            str(getattr(response, "content", "") or ""), payload.get("model", ""),
        )
    except Exception as exc:  # noqa: BLE001 - 落库失败留痕，响应已生成
        logger.warning("记忆代理落库失败（%s）", type(exc).__name__)
    return JSONResponse(content=payload, headers={"X-Request-Id": ctx["request_id"]})
