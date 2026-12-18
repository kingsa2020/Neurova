# -*- coding: utf-8 -*-
"""Core F-43：远程部署线程异常诚实失败、SSH 连接失败关闭客户端。"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from neurova.tunnel import remote_deploy as RD


class _FakeChannel:
    def __init__(self, rc=0):
        self._rc = rc

    def recv_exit_status(self):
        return self._rc


class _FakeStream:
    def __init__(self, text="", rc=0):
        self._text = text.encode("utf-8")
        self.channel = _FakeChannel(rc)

    def read(self):
        return self._text


class _FakeClient:
    def __init__(self, connectError=None, script=None):
        self.connectError = connectError
        self.script = script or []
        self.closed = False
        self.connected = False

    def connect(self, **kwargs):
        if self.connectError is not None:
            raise self.connectError
        self.connected = True

    def exec_command(self, command, timeout=None):
        for key, rc, out in self.script:
            if key in command:
                return _FakeStream(), _FakeStream(out, rc), _FakeStream("")
        return _FakeStream(), _FakeStream("", 0), _FakeStream("")

    def close(self):
        self.closed = True


def _waitDone(taskId, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = RD.getDeployTask(taskId)
        if view and view["state"] != "running":
            return view
        time.sleep(0.01)
    return RD.getDeployTask(taskId)


@pytest.fixture
def deploy_env(monkeypatch, tmp_path):
    from neurova.tunnel import connection_config as CC
    from neurova.web_reach import credentials as cred_mod

    store = cred_mod.UserCredentialStore(base_dir=str(tmp_path / "creds"))
    monkeypatch.setattr(cred_mod, "get_credential_store", lambda base_dir="": store)
    monkeypatch.setattr(RD, "log_audit", lambda *a, **kw: None)
    path = CC.configFilePath()
    if path.exists():
        path.unlink()
    RD.setSshClientFactory(None)
    yield CC
    RD.setSshClientFactory(None)
    if path.exists():
        path.unlink()


def testExecuteDeployPreSessionExceptionMarksFailed(deploy_env, monkeypatch):
    """凭据读取等线程前置异常不得留下永 running 任务。"""
    def boom(*args, **kwargs):
        raise RuntimeError("credential store down")

    monkeypatch.setattr(RD, "_deployCredentials", boom)
    started = RD.startRemoteDeploy("u1", {
        "host": "192.0.2.10", "username": "root", "password": "pw-1",
    })
    view = _waitDone(started["task_id"])
    assert view["state"] == "failed", f"线程异常后任务仍为 {view['state']}"
    assert "credential store down" in view["error"]


def testExecuteDeployPostStepExceptionMarksFailedAndClosesSession(deploy_env, monkeypatch):
    fake = _FakeClient(script=[
        ("id -u", 0, "0"),
        ("cat /etc/neurova-relay/enrollment_token", 0, "pre-token"),
        ("curl", 0, "200"),
    ])
    RD.setSshClientFactory(lambda: fake)
    CC = deploy_env

    def boomConfig(*args, **kwargs):
        raise RuntimeError("config apply failed")

    monkeypatch.setattr(CC, "setConnectionConfig", boomConfig)
    started = RD.startRemoteDeploy("u1", {
        "host": "192.0.2.10", "username": "root", "password": "pw-1",
        "relay_port": 8443,
    })
    view = _waitDone(started["task_id"])
    assert view["state"] == "failed", f"后置异常后任务状态 {view['state']}"
    assert "config apply failed" in view["error"]
    assert fake.closed, "异常退出路径未关闭 SSH 客户端"


def testSshSessionConnectFailureClosesClient(monkeypatch):
    from neurova.computer_use import ssh_runner

    fake = _FakeClient(connectError=RuntimeError("auth failed"))
    monkeypatch.setattr(
        ssh_runner, "_buildClient",
        lambda **kwargs: (fake, object()),
    )
    monkeypatch.setattr("neurova.security.ssh_host_store.get_ssh_host_store", lambda: object())
    session = RD._SshSession(
        host="192.0.2.10", port=22, username="root", password="pw", key_text=None,
    )
    with pytest.raises(RuntimeError, match="auth failed"):
        session.connect()
    assert fake.closed, "_SshSession 连接失败未关闭 client"


def testRunSshCommandConnectFailureClosesClient(monkeypatch):
    from neurova.computer_use import ssh_runner

    fake = _FakeClient(connectError=RuntimeError("connection refused"))
    monkeypatch.setattr(
        ssh_runner, "_buildClient",
        lambda **kwargs: (fake, object()),
    )
    with pytest.raises(Exception):
        ssh_runner.run_ssh_command(
            "192.0.2.10", "id", user="root", password="pw", host_key_store=object(),
        )
    assert fake.closed, "run_ssh_command 连接失败未关闭 client"
