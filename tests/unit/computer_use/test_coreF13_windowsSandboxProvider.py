# -*- coding: utf-8 -*-
"""Core F-13：Windows Sandbox 提供者的来宾入口、地址配置与资源清理。"""
from __future__ import annotations

from pathlib import Path

import pytest

from neurova.computer_use.sandbox_provider import WindowsSandboxProvider


class _Proc:
    def __init__(self):
        self.terminated = False
        self.killed = False

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True


def testWsbCommandStartsRealGuestEntryOnAllInterfaces():
    from neurova.computer_use.sandbox_provider import WindowsSandboxProvider

    xml = WindowsSandboxProvider(guest_port=8765).build_wsb("TOKEN123")
    assert "run_guest_agent.py" in xml
    assert "--host 0.0.0.0" in xml, "来宾服务必须监听 0.0.0.0，否则宿主不可达"
    assert "--port 8765" in xml
    assert "--token-file" in xml
    assert "TOKEN123" not in xml, "一次性 token 不得明文进 .wsb/命令行（§3.3-4）"


def testGuestHostConfigurationDrivesBaseUrl():
    prov = WindowsSandboxProvider(guest_port=8765, guest_host="172.16.0.5")
    assert prov.base_url == "http://172.16.0.5:8765"


def testDestroyKillsAndRemovesWsbFile():
    launched = []
    proc = _Proc()

    def fakeRunner(cmd):
        launched.append(cmd)
        return proc

    prov = WindowsSandboxProvider(runner=fakeRunner)
    session = prov.create("u1")
    wsbPath = Path(launched[0][1])
    assert wsbPath.exists()
    wsbText = wsbPath.read_text(encoding="utf-8")
    assert session.token not in wsbText, "token 不得落入 .wsb"
    prov.destroy(session)
    assert proc.terminated or proc.killed
    assert not wsbPath.exists(), "destroy 必须清掉临时 .wsb 文件"


def testLaunchFailureLeavesNoWsbFile():
    created = []

    def fakeRunner(cmd):
        created.append(cmd[1])
        raise OSError("sandbox launch failed")

    prov = WindowsSandboxProvider(runner=fakeRunner)
    with pytest.raises(OSError):
        prov.create("u2")
    assert created and not Path(created[0]).exists()


def testShippedGuestEntryExists():
    from pathlib import Path as _Path

    assert _Path("neurova/guest_agent/run_guest_agent.py").is_file()
