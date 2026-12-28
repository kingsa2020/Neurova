# -*- coding: utf-8 -*-
"""F-51 小逻辑/资源缺陷子集：shell 超时回收、computer 默认根、plans/build ACL 单源、磁盘探测失败语义。

根因：
- `computer.shell` 超时分支未 kill/wait 子进程（wait_for 取消 communicate 后 proc 残留）；
- `computer._resolve_safe_path` 默认根为 `Path.cwd()`，行为随启动目录漂移；
- `plans.py`/`build_mode.py` 自写属主判定且只看运行实例，config_only（仅登记）属主被拒；
- `health_checks.check_disk` `except Exception: return True, "Disk check skipped"` 把探测失败报健康；
- `console_session_views._find_session_target` docstring 仍写「空 user_id 视为共享」，与实现相反。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException


def testShellTimeoutTerminatesAndReapsProcess(monkeypatch):
    import neurova.api.endpoints.computer as comp

    class _FakeKiller:
        async def wait(self):
            return 0

    class _FakeProc:
        pid = 987654
        returncode = None

        def __init__(self):
            self.killed = False
            self.waited = False

        async def communicate(self):
            raise asyncio.TimeoutError

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            self.returncode = -9
            return -9

    proc = _FakeProc()

    async def fakeShell(*args, **kwargs):
        return proc

    async def fakeExec(*args, **kwargs):
        return _FakeKiller()

    monkeypatch.setattr(comp.asyncio, "create_subprocess_shell", fakeShell)
    monkeypatch.setattr(comp.asyncio, "create_subprocess_exec", fakeExec)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(comp.shell(comp.ShellRequest(command="sleep 10", timeout=1)))
    assert exc.value.status_code == 408
    assert proc.killed or proc.returncode is not None, "超时后子进程未终止"
    assert proc.waited, "超时后子进程未回收（未 await wait）"


def testComputerDefaultRootIsStableAcrossCwd(tmp_path, monkeypatch):
    import neurova.api.endpoints.computer as comp
    from neurova.core.data_root import dataPath

    dataRoot = tmp_path / "dataRoot"
    dataRoot.mkdir()
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(dataRoot))
    monkeypatch.delenv("NEUROVA_COMPUTER_ROOT", raising=False)
    cwd1 = tmp_path / "cwd1"
    cwd2 = tmp_path / "cwd2"
    cwd1.mkdir()
    cwd2.mkdir()
    monkeypatch.chdir(cwd1)
    p1 = comp._resolve_safe_path("a.txt")
    monkeypatch.chdir(cwd2)
    p2 = comp._resolve_safe_path("a.txt")
    assert p1 == p2, "默认根随 CWD 漂移"
    assert p1 == (Path(dataPath("computer_root")) / "a.txt").resolve()


def testPlansAndBuildModeAclUsesAgentAccessSingleSource(monkeypatch):
    import neurova.api.agent_access as aa
    import neurova.api.endpoints.build_mode as build
    import neurova.api.endpoints.plans as plans

    monkeypatch.setattr(plans, "_get_agent", lambda agent_id: None)
    monkeypatch.setattr(build, "_get_agent", lambda agent_id: None)
    monkeypatch.setattr(aa, "agentOwnerById", lambda agent_id: "u1" if agent_id == "config-only" else None)

    assert plans._user_can_access_agent("u1", "config-only", "user") is True
    assert plans._user_can_access_agent("u2", "config-only", "user") is False
    assert build._user_can_access_agent("u1", "config-only", "user") is True
    assert build._user_can_access_agent("u2", "config-only", "user") is False


def testAgentAccessWrappersRouteToSharedUserCanAccessAgent(monkeypatch):
    import neurova.api.agent_access as aa
    import neurova.api.endpoints.build_mode as build
    import neurova.api.endpoints.chat as chat
    import neurova.api.endpoints.plans as plans

    calls = []

    def spy(user_id, agent_id, role="user", **kw):
        calls.append((user_id, agent_id, role, kw.get("requireInstance", False)))
        return True

    monkeypatch.setattr(aa, "userCanAccessAgent", spy, raising=False)
    assert plans._user_can_access_agent("u1", "a1", "user") is True
    assert build._user_can_access_agent("u1", "a1", "user") is True
    assert chat._user_can_access_agent("u1", "a1", "user") is True
    assert [c[1] for c in calls] == ["a1", "a1", "a1"]
    assert calls[0][3] is False and calls[1][3] is False
    assert calls[2][3] is True, "chat 执行门必须保持 requireInstance 语义"


def testHealthDiskProbeFailureReportsUnhealthy(monkeypatch):
    import psutil

    from neurova.api.health_checks import _register_default_health_checks
    from neurova.core.health_checker import HealthChecker, HealthStatus

    checker = HealthChecker()
    _register_default_health_checks(checker)

    def boom(path):
        raise RuntimeError("disk probe failed")

    monkeypatch.setattr(psutil, "disk_usage", boom)
    result = checker.run_check("disk")
    assert result is not None
    assert result.status == HealthStatus.UNHEALTHY, f"磁盘探测故障被报成健康: {result}"
    assert "disk" in result.message.lower()


def testFindSessionTargetDocstringMatchesImplementedOwnership():
    from neurova.api.endpoints import console_session_views as views

    doc = views._find_session_target.__doc__ or ""
    assert "空 user_id 视为" not in doc, "docstring 仍写空属主共享，与 _check_session_ownership 相反"
    assert "主管理员" in doc or "空属主" in doc
