# -*- coding: utf-8 -*-
"""AS-5 子进程环境隔离红灯契约：宿主密钥不可见、系统必需可见、显式 env 通道保留。"""
from __future__ import annotations

import sys

import pytest

from neurova.execution_layers.subprocess_env import (
    buildSubprocessEnv,
    isSensitiveEnvKey,
)


class TestEnvBuilder:
    def testStripsSecretsAndKeepsSystemKeys(self):
        base = {
            "PATH": r"C:\Windows\System32",
            "USERPROFILE": r"C:\Users\someone",
            "TEMP": r"C:\Temp",
            "OPENAI_API_KEY": "sk-secret",
            "GITHUB_TOKEN": "ghp-secret",
            "MY_SERVICE_SECRET": "s3cr3t",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "NEUROVA_MASTER_KEY": "master-secret",
            "NEUROVA_JWT_SECRET": "jwt-secret",
            "NEUROVA_FOO": "internal",
            "DB_PASSWORD": "pw",
        }
        env = buildSubprocessEnv(base)
        assert env["PATH"] == r"C:\Windows\System32"
        assert env["USERPROFILE"] == r"C:\Users\someone"
        assert env["TEMP"] == r"C:\Temp"
        for key in (
            "OPENAI_API_KEY", "GITHUB_TOKEN", "MY_SERVICE_SECRET",
            "AWS_SECRET_ACCESS_KEY", "NEUROVA_MASTER_KEY", "NEUROVA_JWT_SECRET",
            "NEUROVA_FOO", "DB_PASSWORD",
        ):
            assert key not in env, key

    def testExplicitOverridesAllowed(self):
        env = buildSubprocessEnv({"PATH": "x"}, {"TEST_VAR": "hello_env"})
        assert env["TEST_VAR"] == "hello_env"

    def testSensitiveKeyClassifier(self):
        for key in ("API_KEY", "X_TOKEN", "A_SECRET", "PASSWORD", "NEUROVA_ANY", "AWS_ACCESS_KEY_ID"):
            assert isSensitiveEnvKey(key) is True, key
        for key in ("PATH", "HOME", "USERPROFILE", "TEMP", "PYTHONIOENCODING"):
            assert isSensitiveEnvKey(key) is False, key

    def testNoMutationOfBaseMapping(self):
        base = {"PATH": "x", "OPENAI_API_KEY": "secret"}
        snapshot = dict(base)
        buildSubprocessEnv(base)
        assert base == snapshot

    def testShellEnvWithProjectVenvStripsSecrets(self):
        from neurova.execution_engine.shell_environment import shellEnvWithProjectVenv

        env = shellEnvWithProjectVenv({
            "PATH": r"C:\Windows\System32",
            "NEUROVA_MASTER_KEY": "master",
            "OPENAI_API_KEY": "sk-secret",
            "USERPROFILE": r"C:\Users\u",
        })
        assert r"C:\Windows\System32" in env["PATH"]
        assert env["USERPROFILE"] == r"C:\Users\u"
        assert "NEUROVA_MASTER_KEY" not in env
        assert "OPENAI_API_KEY" not in env


class TestLocalExecutorIsolation:
    @pytest.mark.asyncio
    async def testRealSubprocessCannotReadHostSecret(self, monkeypatch):
        from neurova.execution_layers import LocalExecutor

        monkeypatch.setenv("NEUROVA_TEST_SECRET_TOKEN", "should-never-leak")
        monkeypatch.setenv("TEST_INTERNAL_API_KEY", "also-never-leak")
        executor = LocalExecutor(runtime_id="test_env_isolation")
        result = await executor.exec(
            command=sys.executable,
            args=["-c", (
                "import os; "
                "print('LEAK1=' + os.environ.get('NEUROVA_TEST_SECRET_TOKEN', '')); "
                "print('LEAK2=' + os.environ.get('TEST_INTERNAL_API_KEY', '')); "
                "print('PATH=' + str(bool(os.environ.get('PATH')))); "
                "print('EXPLICIT=' + os.environ.get('EXPLICIT_OK', ''))"
            )],
            env={"EXPLICIT_OK": "visible"},
        )
        assert result.success is True
        out = result.stdout or ""
        assert "should-never-leak" not in out
        assert "also-never-leak" not in out
        lines = out.splitlines()
        assert "LEAK1=" in lines and "LEAK2=" in lines
        assert "PATH=True" in out
        assert "EXPLICIT=visible" in out
