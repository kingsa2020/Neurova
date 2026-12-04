# -*- coding: utf-8 -*-
"""J8 评测代码动作车道（code_exec）：解析白名单 + 沙箱执行 + 适配器口径。

契约：
- AST 白名单：导入/调用越界 → invalid（不执行）；
- eval/exec/compile/__import__ 恒禁；bash/ask_user/todo 按 flags 开关；
- 未开 batch 时多条顶层语句 → invalid；
- 独立 terminate(...) 字面量 → finished；
- 沙箱：-I 子进程、代理 env 清洗、超时 kill、输出有界、每步状态不跨步；
- 适配器：invalid 步不触达 runner 且计数，episode 形状与单阶段一致。
"""
from __future__ import annotations

import asyncio
import os
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture()
def clean_proxy_env(monkeypatch):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                "http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.setenv(key, "http://proxy.example:7890")
    yield


class TestParseCodeAction:
    def test_disallowed_import_invalid(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        action = parseCodeAction("import socket\nprint(1)", CuaFeatureFlags(enable_code=True))
        assert action["action_type"] == "FAIL"
        assert "socket" in action["error"]

    def test_dangerous_calls_always_blocked(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        for call in ("eval('1')", "exec('1')", "compile('1','x','exec')",
                     "__import__('os')"):
            action = parseCodeAction(call, CuaFeatureFlags(enable_code=True))
            assert action["action_type"] == "FAIL", call

    def test_batch_off_rejects_multi_statement(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        code = "x = 1\ny = 2"
        assert parseCodeAction(code, CuaFeatureFlags(enable_code=True))["action_type"] == "FAIL"
        ok = parseCodeAction(code, CuaFeatureFlags(enable_code=True, enable_batch=True))
        assert ok["action_type"] == "code_exec"

    def test_bash_helper_requires_flag(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        blocked = parseCodeAction("bash('ls')", CuaFeatureFlags(enable_code=True))
        assert blocked["action_type"] == "FAIL"
        ok = parseCodeAction(
            "bash('ls')", CuaFeatureFlags(enable_code=True, enable_bash=True)
        )
        assert ok["action_type"] == "code_exec"

    def test_terminate_literal_becomes_finished(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        action = parseCodeAction(
            "terminate(status='success', answer='done')",
            CuaFeatureFlags(enable_code=True),
        )
        assert action["action_type"] == "finished"
        assert action["status"] == "success"

    def test_syntax_error_invalid(self):
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags, parseCodeAction

        action = parseCodeAction("def broken(:", CuaFeatureFlags(enable_code=True))
        assert action["action_type"] == "FAIL"


class TestSandbox:
    def test_stdout_and_returncode(self, tmp_path):
        from neurova.benchmark.cua_code_lane import runInSandbox

        result = runInSandbox("print(2 + 2)", timeout_s=15, workdir=str(tmp_path))
        assert result["returncode"] == 0
        assert result["stdout"].strip() == "4"
        assert result["timed_out"] is False

    def test_timeout_kills(self, tmp_path):
        from neurova.benchmark.cua_code_lane import runInSandbox

        result = runInSandbox("while True:\n    pass", timeout_s=1, workdir=str(tmp_path))
        assert result["timed_out"] is True

    def test_output_truncated(self, tmp_path):
        from neurova.benchmark.cua_code_lane import OUTPUT_LIMIT_CHARS, runInSandbox

        result = runInSandbox("print('x' * 100000)", timeout_s=15, workdir=str(tmp_path))
        assert len(result["stdout"]) <= OUTPUT_LIMIT_CHARS
        assert result["truncated"] is True

    def test_state_not_shared_across_steps(self, tmp_path):
        from neurova.benchmark.cua_code_lane import runInSandbox

        first = runInSandbox("x = 41", timeout_s=15, workdir=str(tmp_path))
        assert first["returncode"] == 0
        second = runInSandbox("print(x)", timeout_s=15, workdir=str(tmp_path))
        assert second["returncode"] != 0
        assert "NameError" in second["stderr"]

    def test_proxy_env_scrubbed(self, tmp_path, clean_proxy_env):
        from neurova.benchmark.cua_code_lane import runInSandbox

        code = "import os\nprint(os.environ.get('HTTP_PROXY'))"
        result = runInSandbox(code, timeout_s=15, workdir=str(tmp_path))
        assert result["stdout"].strip() == "None"

    def test_scrub_env_pure(self):
        from neurova.benchmark.cua_code_lane import scrubSandboxEnv

        env = scrubSandboxEnv({"HTTP_PROXY": "x", "PATH": "y", "OTHER": "z"})
        assert "HTTP_PROXY" not in env
        assert env["PATH"] == "y" and env["OTHER"] == "z"


class TestCodeExecAdapter:
    def _executor(self):
        frames = {"n": 0}

        class FakeExecutor:
            async def execute(self, tool, params):
                frames["n"] += 1
                return {"success": True, "frame": frames["n"]}

        return FakeExecutor()

    def test_invalid_step_skips_runner_and_counts(self):
        from neurova.benchmark.cua_eval import CodeExecEpisodeAdapter
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags

        ran = []

        def runner(code, step):
            ran.append(step)
            return {"returncode": 0, "stdout": "", "stderr": "", "timed_out": False}

        adapter = CodeExecEpisodeAdapter(
            self._executor(),
            codeByTaskId={"t1": ["import socket", "print(1)"]},
            runner=runner,
            flags=CuaFeatureFlags(enable_code=True),
        )
        task = SimpleNamespace(task_id="t1", instruction="do")
        evidence = asyncio.run(adapter(task))
        assert ran == [2]  # 第二步（合法）才执行；第一步 invalid 未触达
        assert evidence["action_invalid"] == 1
        assert evidence["action_results"][0]["invalid"] is True
        assert evidence["last_action_tool"] == "code_exec"
        assert evidence["terminal"]["frame"] == 2  # 步后帧 + 终态帧

    def test_valid_steps_shape_matches_single_lane(self):
        from neurova.benchmark.cua_eval import CodeExecEpisodeAdapter
        from neurova.benchmark.cua_code_lane import CuaFeatureFlags

        def runner(code, step):
            return {"returncode": 0, "stdout": f"step{step}", "stderr": "",
                    "timed_out": False}

        adapter = CodeExecEpisodeAdapter(
            self._executor(),
            codeByTaskId={"t1": ["print(1)"]},
            runner=runner,
            flags=CuaFeatureFlags(enable_code=True),
        )
        task = SimpleNamespace(task_id="t1", instruction="do")
        evidence = asyncio.run(adapter(task))
        assert evidence["task_id"] == "t1"
        assert evidence["action_invalid"] == 0
        assert evidence["action_results"][0]["tool"] == "code_exec"
        assert "step1" in evidence["action_results"][0]["result"]["stdout"]
        assert "terminal" in evidence
