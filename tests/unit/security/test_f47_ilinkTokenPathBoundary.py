# -*- coding: utf-8 -*-
"""F-47：iLink token_file 路径约束（仅数据根 / ~/.Neurova）与读取失败显式。

根因：`channel_config`/`wechat_ilink`/`wechat_auth` 直接对配置里的 `token_file` 做
`expanduser` 后读写任意本机路径（可指向私钥/系统文件并随 base_url 外送）；读失败被
`except OSError: return ""` 吞成「未登录」。
"""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def isolatedRoots(tmp_path, monkeypatch):
    dataRoot = tmp_path / "dataRoot"
    home = tmp_path / "home"
    dataRoot.mkdir()
    home.mkdir()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(dataRoot))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return tmp_path, dataRoot, home


def testTokenFileOutsideAllowedRootsRejected(isolatedRoots):
    from neurova.api.endpoints import channel_config as cc

    tmp_path, _dataRoot, _home = isolatedRoots
    outside = tmp_path / "outside_token"
    with pytest.raises(ValueError):
        cc._wechat_extra_token_file({"token_file": str(outside)})


def testTokenFileAllowedInDataRootAndLegacyNamespace(isolatedRoots):
    from neurova.api.endpoints import channel_config as cc

    tmp_path, dataRoot, home = isolatedRoots
    inside = dataRoot / "ilink_token"
    resolved = cc._wechat_extra_token_file({"token_file": str(inside)})
    assert resolved == str(inside.resolve())

    defaultResolved = cc._wechat_extra_token_file({})
    assert defaultResolved == str((home / ".Neurova" / "weixin_bot_token").resolve())


def testTokenFileTraversalRejected(isolatedRoots):
    from neurova.api.endpoints import channel_config as cc

    tmp_path, dataRoot, _home = isolatedRoots
    escaping = str(dataRoot / ".." / "outside_token")
    with pytest.raises(ValueError):
        cc._wechat_extra_token_file({"token_file": escaping})


def testWechatILinkAdapterRejectsOutsideTokenPath(isolatedRoots):
    from neurova.channels.base import ChannelConfig
    from neurova.channels.wechat_ilink import WeChatILinkAdapter

    tmp_path, _dataRoot, _home = isolatedRoots
    cfg = ChannelConfig(
        channel_type="wechat", enabled=True,
        extra={"token_file": str(tmp_path / "outside_token")},
    )
    with pytest.raises(ValueError):
        WeChatILinkAdapter(cfg)


def testWechatILinkAdapterReadFailureIsExplicit(isolatedRoots):
    from neurova.channels.base import ChannelConfig
    from neurova.channels.wechat_ilink import WeChatILinkAdapter

    _tmp, dataRoot, _home = isolatedRoots
    tokenDir = dataRoot / "token_is_directory"
    tokenDir.mkdir()
    cfg = ChannelConfig(
        channel_type="wechat", enabled=True,
        extra={"token_file": str(tokenDir)},
    )
    with pytest.raises(OSError):
        WeChatILinkAdapter(cfg)


def testChannelConfigEndpointRejectsOutsideTokenPath(isolatedRoots, monkeypatch):
    from fastapi import HTTPException

    from neurova.api.endpoints import channel_config as cc

    tmp_path, _dataRoot, _home = isolatedRoots
    saved = []
    monkeypatch.setattr(cc, "_save_store", lambda store: saved.append(store))
    request = cc.ChannelConfigRequest(
        channel_type="wechat",
        enabled=True,
        extra={"mode": "ilink", "bot_token": "tok", "token_file": str(tmp_path / "outside")},
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(cc.create_or_update_config(
            request, current_user={"user_id": "u", "username": "u", "role": "admin"},
        ))
    assert exc.value.status_code == 400
    assert not saved, "非法 token_file 配置仍被保存"


def testLegacyWechatAuthRejectsOutsideTokenPath(isolatedRoots, monkeypatch):
    from neurova.channels import wechat_auth as wa
    from neurova.channels.wechat import WeChatAdapter

    tmp_path, _dataRoot, _home = isolatedRoots
    # 旧实现会走到二维码请求；这里确保即使旧路径执行也不出网
    monkeypatch.setattr(wa, "REQUESTS_AVAILABLE", False)
    adapter = WeChatAdapter()
    with pytest.raises(ValueError):
        adapter.authenticate({
            "mode": "ilink", "bot_token": "",
            "token_file": str(tmp_path / "outside_token"),
        })
