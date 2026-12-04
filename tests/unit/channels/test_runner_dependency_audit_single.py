# -*- coding: utf-8 -*-
"""runner 子进程依赖审计只跑一次（审计 2026-12-03 §6.4）。

runnerMain 在握手前先 runDependencyAudit 一次，结果赋给 audit 后从不使用；
紧接着 buildHello 内部又跑一次同一审计。轻模块渠道只是多一次 import
探测，重依赖渠道则把启动探针翻倍。本用例走内置 echo 入口与假帧 IO，
在真实 runnerMain 控制流上数审计次数。
"""

from neurova.channels import runner_main, runner_protocol
from neurova.channels.runner_spec import LaunchSpec


def _spec() -> LaunchSpec:
    return LaunchSpec.from_dict({
        "channel_type": "echo",
        "entrypoint": "builtin:echo",
        "agent_id": "agent-a",
        "instance_key": "agent-a:echo",
        "required_deps": [],
    })


def testRunnerMainAuditsDependenciesOnce(monkeypatch):
    calls = []

    def _audit(deps):
        calls.append(tuple(deps or ()))
        return {"ok": True, "missing": []}

    monkeypatch.setattr(runner_protocol, "runDependencyAudit", _audit)
    # 审计只允许发生在 buildHello 内；runner_main 若再导入/预跑一次，下面的
    # 计数会变 2（旧实现即如此），这条静态断言同时钉住"不许再绑这个引用"。
    assert "runDependencyAudit" not in vars(runner_main), "runner_main 又绑定了预跑审计"
    monkeypatch.setattr(runner_main, "readFrame", lambda _stdin: {"op": "not-ready"})

    sent = []

    class _Sink:
        def __init__(self, *_a):
            pass

        def send(self, frame):
            sent.append(frame)

    monkeypatch.setattr(runner_main, "_FrameWriter", _Sink)

    rc = runner_main.runnerMain(_spec())
    assert rc == 2, "宿主未 ready 时子进程应如实退出 2"
    assert len(sent) == 1 and sent[0].get("op") == "hello"
    assert len(calls) == 1, f"依赖审计跑了 {len(calls)} 次（应为 1）：{calls}"
