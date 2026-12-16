"""A11-01（P0）红灯：同步会话入站不得按客户端指定的 agent_id 驱动他人在载 Agent。

根因：`POST /v1/sync/sessions` 把 `body.agent_id` 原样交给 create_session，
`_dispatchSyncMessage` → `channel_router.process_inbound` 再按该 agent_id 取
在载 Agent 执行——全程没有 agent 属主门。任意登录用户可为受害者 Agent 建
sync 会话并以其密钥/记忆/工具面执行，回复回自己会话可读。

判据：创建会话按 `requireAgentOwner` 判属主（非属主 403、属主 200、admin 200）；
派发前按 `session.agent_id` 复验（REST/WS 双入口，单点 `_dispatchSyncMessage`），
被拒不得先广播进历史、不得调用 Agent。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from neurova.api.auth import create_access_token
from neurova.api.endpoints import session_sync as syncMod
from neurova.channels.manager import ChannelManager
from neurova.sync.session_sync_manager import EventType, reset_session_sync_manager
from tests.auth_headers import bearerHeaders, pinJwtSecret

_VICTIM_AGENT = "victim-agent"
_ALICE_AGENT = "alice-agent"


class _Agent:
    """事实替身：只记录调用，不冒充真实 LLM。"""

    def __init__(self, owner: str):
        self.config = SimpleNamespace(owner_user_id=owner)
        self.current_reasoning = ""
        self.calls: list[dict] = []

    async def chat(self, user_input: str, session_id: str, metadata: dict) -> dict:
        self.calls.append({"user_input": user_input, "session_id": session_id, "metadata": dict(metadata)})
        return {"text": f"reply:{user_input}"}


def _token(uid: str, role: str = "user") -> str:
    return create_access_token(
        {"sub": uid, "username": uid, "role": role, "neuser_id": uid, "tenant_id": "default"}
    )


@pytest.fixture()
def env():
    pinJwtSecret()
    reset_session_sync_manager()
    ChannelManager._instance = None
    victim = _Agent("alice")
    mine = _Agent("bob")
    from neurova.api.endpoints import set_app_state

    set_app_state({
        "agents": {_VICTIM_AGENT: victim, _ALICE_AGENT: mine},
        "default_agent_id": _VICTIM_AGENT,
    })
    app = FastAPI()
    app.include_router(syncMod.router, prefix="/api/v1/sync")
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            manager=syncMod.get_session_sync_manager(),
            victim=victim,
            mine=mine,
        )
    set_app_state({})
    reset_session_sync_manager()
    ChannelManager._instance = None


def testNonOwnerCannotCreateSessionForAnotherAgent(env):
    r = env.client.post(
        "/api/v1/sync/sessions",
        json={"user_id": "", "agent_id": _VICTIM_AGENT},
        headers=bearerHeaders("bob"),
    )
    assert r.status_code == 403, (
        f"非属主为用户 bob 用 alice 的 agent 建 sync 会话未被拒：{r.status_code} {r.text[:160]}"
    )
    assert not any(
        s.user_id == "bob" and s.agent_id == _VICTIM_AGENT for s in env.manager._sessions.values()
    ), "403 之外不得留下会话副作用"


def testOwnerCanCreateSessionForOwnAgent(env):
    r = env.client.post(
        "/api/v1/sync/sessions",
        json={"user_id": "", "agent_id": _ALICE_AGENT},
        headers=bearerHeaders("bob"),
    )
    assert r.status_code == 200, r.text
    assert r.json()["agent_id"] == _ALICE_AGENT


def testAdminCanCreateSessionForAnyAgent(env):
    r = env.client.post(
        "/api/v1/sync/sessions",
        json={"user_id": "", "agent_id": _VICTIM_AGENT},
        headers=bearerHeaders("root", role="admin"),
    )
    assert r.status_code == 200, r.text


def testDispatchRechecksAgentOwnerOnRest(env):
    sid = "bob-session-stale-agent"
    env.manager.register_or_create_session(session_id=sid, user_id="bob", agent_id=_VICTIM_AGENT)

    r = env.client.post(
        f"/api/v1/sync/sessions/{sid}/messages",
        json={"content": "steal"},
        headers=bearerHeaders("bob"),
    )
    assert r.status_code == 403, f"会话属主 bob 用 alice 的 agent 发消息未被拒：{r.status_code} {r.text[:160]}"
    assert env.victim.calls == [], "被拒请求仍调用了受害者 Agent"
    events = env.manager.get_session(sid).history
    assert not any(e.event_type == EventType.USER_MESSAGE for e in events), (
        "被拒请求在 403 之前已把 USER_MESSAGE 广播进会话历史"
    )


def testDispatchRechecksAgentOwnerOnWebSocket(env):
    sid = "bob-session-ws-stale-agent"
    env.manager.register_or_create_session(session_id=sid, user_id="bob", agent_id=_VICTIM_AGENT)
    url = f"/api/v1/sync/ws/{sid}?channel_type=web&token={_token('bob')}"

    with env.client.websocket_connect(url) as ws:
        assert ws.receive_json().get("type") == "sync_hello"
        while True:
            frame = ws.receive_json()
            if frame.get("event_type") == EventType.CHANNEL_CONNECTED.value:
                break
        ws.send_json({"type": "user_message", "content": "steal"})
        reply = ws.receive_json()
        assert reply.get("error"), f"WS 入站越权未被拒（收到了普通帧）：{reply}"

    assert env.victim.calls == [], "WS 越权入站仍调用了受害者 Agent"


def testOwnerDispatchStillReachesOwnAgent(env):
    sid = "bob-session-own-agent"
    env.manager.register_or_create_session(session_id=sid, user_id="bob", agent_id=_ALICE_AGENT)

    r = env.client.post(
        f"/api/v1/sync/sessions/{sid}/messages",
        json={"content": "hello"},
        headers=bearerHeaders("bob"),
    )
    assert r.status_code == 200, r.text
    assert len(env.mine.calls) == 1, "属主对自己的 agent 发消息被误挡"


def testMessageMetadataCannotOverrideSessionAgentId(env):
    """R5 同根因第二命中点：客户端 metadata 曾覆盖 message_metadata['agent_id']。

    即使会话属主通过、session.agent_id 是自己的 agent，请求体里塞
    `metadata.agent_id=<他人在载 agent>` 也能把 channel_router 的 lookup 改道。
    权威字段必须后写、不可被客户端覆盖。
    """
    sid = "bob-session-metadata-override"
    env.manager.register_or_create_session(session_id=sid, user_id="bob", agent_id=_ALICE_AGENT)

    r = env.client.post(
        f"/api/v1/sync/sessions/{sid}/messages",
        json={"content": "hello", "metadata": {"agent_id": _VICTIM_AGENT}},
        headers=bearerHeaders("bob"),
    )
    assert r.status_code == 200, r.text
    assert env.victim.calls == [], "客户端 metadata 把 agent_id 改道到他人 Agent"
    assert len(env.mine.calls) == 1, "权威 session.agent_id 被客户端 metadata 覆盖，自己的 Agent 未收到消息"
