# -*- coding: utf-8 -*-
"""身份门只能有一份实现；C8 根修后只认严格 Authorization 头。

历史（§6-28 登记）：`api/auth.py` 与 `api/deps.py` 曾有**同名不同体**的
`get_current_user`，deps 版额外接受 `?access_token=`（`BearerOrQuery`）。这造成
override 打错对象静默失效与无法从名字判断凭证来源两类故障；F-17 先收口为严格门 +
资源标签显式 allowQuery 别名，C8 再把 `?access_token=` 兼容面也退役（web / Android /
Harmony 均已改用 60s 单文件 file ticket），仓内只剩严格门与 `?ticket=` 门。

`verify_access_token` → `verify_token` 实测只 `return None` 从不抛，所以任何入口
都不加 `except Exception` 兜底（教义第 6 条：不带冗余兜底）。
"""

import inspect
import typing

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from neurova.api import auth as auth_mod
from neurova.api import deps as deps_mod


@pytest.fixture
def token():
    from neurova.api.auth import create_access_token

    return create_access_token({"sub": "alice", "neuser_id": "ne-alice"})


def _appFor(dependency):
    app = FastAPI()

    @app.get("/probe")
    async def probe(user: typing.Dict[str, typing.Any] = Depends(dependency)):
        return {"user_id": user.get("user_id"), "neuser_id": user.get("neuser_id")}

    @app.get("/probe-optional")
    async def probeOptional(user: typing.Optional[dict] = Depends(dependency)):
        return {"user": user and user.get("user_id")}

    return app


def _status(dep, *, header=None, query=None, optional=False):
    client = TestClient(_appFor(dep))
    path = "/probe-optional" if optional else "/probe"
    headers = {"Authorization": f"Bearer {header}"} if header else {}
    params = {"access_token": query} if query else {}
    resp = client.get(path, headers=headers, params=params)
    if resp.status_code == 422:  # optional 门返回 None 时端点自身仍 200
        return resp.status_code, None
    body = resp.json() if resp.status_code == 200 else None
    return resp.status_code, body


def test_identityDerivationIsSingleSource():
    """deps 里不得再有自己的身份推导实现。"""
    src = inspect.getsource(deps_mod)
    assert "def get_current_user(" not in src, "deps 仍保留第二份 get_current_user 实现"
    assert "def get_optional_user(" not in src, "deps 仍保留第二份 get_optional_user 实现"
    assert "verify_access_token" not in src, "deps 仍在自己校验 token（第二份校验口径）"


def test_overridesCannotMissTheTargetObject():
    """同一路径的依赖必须是**同一个函数对象**——否则 override 会打到空处静默失效。

    这是本缺陷最伤人的地方：它不会红，只会让守卫"看起来没咬住"。
    """
    assert deps_mod.get_current_user is auth_mod.get_current_user, (
        "deps.get_current_user 必须与严格门同对象"
    )
    assert deps_mod.get_optional_user is auth_mod.get_optional_user


def test_queryTokenGateAliasesRetired():
    """C8：旧 query token 门与别名必须全部退役，不得有第二份凭证入口。"""
    for name in (
        "BearerOrQuery", "securityWithQuery",
        "get_current_userWithQueryToken", "get_optional_userWithQueryToken",
    ):
        assert not hasattr(auth_mod, name), f"auth.{name} 仍在"
    for name in ("get_current_user_allowQuery", "get_optional_user_allowQuery"):
        assert not hasattr(deps_mod, name), f"deps.{name} 仍在"


def test_strictGateRejectsQueryToken(token):
    """严格门拒绝 ?access_token=，只认 Authorization 头。"""
    status, _ = _status(auth_mod.get_current_user, query=token)
    assert status == 401, f"严格门竟然接受了查询参数 token：{status}"
    okStatus, body = _status(auth_mod.get_current_user, header=token)
    assert okStatus == 200 and body["user_id"] == "alice", body


def test_optionalGateSemanticsPreserved(token):
    """optional 门：无凭证 None、坏 token 仍 None；query token 不换到身份。"""
    status, body = _status(deps_mod.get_optional_user, optional=True)
    assert (status, body) == (200, {"user": None}), (status, body)
    status, body = _status(deps_mod.get_optional_user, header=token, optional=True)
    assert body == {"user": "alice"}, body
    status, body = _status(deps_mod.get_optional_user, query=token, optional=True)
    assert body == {"user": None}, f"optional 门接受了 query token：{body}"


def test_invalidTokenStillRejectedOnBothEntries(token):
    """入口对"有凭证但无效"都必须 401，不许回落 default/None。"""
    for dep in (auth_mod.get_current_user, deps_mod.get_current_user):
        status, _ = _status(dep, header="tampered.token.value")
        assert status == 401, f"{dep.__name__} 对无效 token 返回 {status}"


def test_theMeEndpointIsAHandlerNotADependency():
    """`endpoints/auth.py:445` 还有个叫 get_current_user 的 **GET /me 处理器**。

    它不是依赖（形参里没有任何 `Depends` 凭证入参，也没人 `Depends()` 它），
    但同名会让人误读为第三份实现、甚至被拿去 override。本条把这个区分钉成事实：
    它是端点，签名只有 request。
    """
    from neurova.api.endpoints import auth as authEndpoints

    handler = authEndpoints.get_current_user
    params = list(inspect.signature(handler).parameters)
    assert params == ["request"], f"GET /me 处理器签名不再是纯 request（{params}）——" \
        "若它开始吃凭证入参，就与身份依赖同名冲突，必须改名"
    assert inspect.iscoroutinefunction(handler), "GET /me 不再是协程端点"
    src = inspect.getsource(authEndpoints)
    head = src.split("async def get_current_user")[0]
    assert '@router.get("/me"' in head, "GET /me 的路径声明离了这函数，本守卫需同步"
