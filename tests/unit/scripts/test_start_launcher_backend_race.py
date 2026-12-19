# -*- coding: utf-8 -*-
"""启动器与后端的启动窗口竞态回归（2026-12-19 添加模型报「操作失败」根因）。

事故链：
1. 冷启动实测约 119s，旧 ``HEALTH_CHECK_TIMEOUT=90`` 先判超时并退出，但
   已拉起的后端子进程继续初始化（成为孤儿）；
2. 用户看到「后端启动失败」后重跑启动器；此时端口尚未被孤儿后端绑定，
   ``check_port`` 仍为 False，于是又拉起第二个后端；
3. 两个后端竞态 bind 9527，先到者（旧孤儿）占住端口，第二个进程完整装配后
   以退出码 3（uvicorn STARTUP_FAILURE）结束；
4. 启动器主循环看到自己拉起的子进程退出，进入清场 ``kill_port``，把**正在
   服务**的旧后端一起杀掉。此后所有请求（含模型页「添加模型」）打不到后端，
   前端只显示兜底文案「操作失败」。

本文件钉住三条判据：超时窗口覆盖冷启动、子进程退出时若已有健康后端接管则
不当作致命失败、启动等待失败时回收本次拉起的子进程避免再留孤儿。
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import start as start_module
from scripts import config as scripts_config


class TestHealthTimeoutCoversColdStart:
    def test_timeoutNotShorterThanObservedColdStart(self):
        """90s 短于实测冷启动约 119s，必须留出余量（>= 180s）。"""
        assert scripts_config.HEALTH_CHECK_TIMEOUT >= 180, (
            "HEALTH_CHECK_TIMEOUT 过短会把正常冷启动判成失败并留下孤儿后端"
        )


class TestBackendExitWithHealthyListener:
    def test_exitCode3WithHealthyListenerIsNotFatal(self):
        """自己拉起的 Backend 以端口冲突退出、但端口已有健康后端 → 不当致命错。"""
        proc = MagicMock()
        proc.poll.return_value = 3
        with patch.object(start_module, "health_check", return_value=True):
            assert start_module._backendExitServedExternally("Backend", proc, 9527) is True

    def test_exitWithUnhealthyListenerIsFatal(self):
        proc = MagicMock()
        proc.poll.return_value = 3
        with patch.object(start_module, "health_check", return_value=False):
            assert start_module._backendExitServedExternally("Backend", proc, 9527) is False

    def test_cleanExitIsNotTreatedAsExternalBackend(self):
        proc = MagicMock()
        proc.poll.return_value = 0
        with patch.object(start_module, "health_check", return_value=True):
            assert start_module._backendExitServedExternally("Backend", proc, 9527) is False

    def test_frontendProcessNeverAdoptedAsBackend(self):
        proc = MagicMock()
        proc.poll.return_value = 3
        with patch.object(start_module, "health_check", return_value=True):
            assert start_module._backendExitServedExternally("Frontend", proc, 9527) is False


class TestStopSpawnedProcesses:
    def test_stopsRunningChildAndClosesLogHandle(self):
        running = MagicMock()
        running.poll.return_value = None
        log_fh = MagicMock()
        with patch.object(start_module, "_terminateProcessTree") as terminate:
            start_module._stopSpawnedProcesses([("Backend", running, log_fh)])
        terminate.assert_called_once_with(running)
        log_fh.close.assert_called_once()

    def test_alreadyExitedChildIsNotTerminatedAgain(self):
        exited = MagicMock()
        exited.poll.return_value = 3
        with patch.object(start_module, "_terminateProcessTree") as terminate:
            start_module._stopSpawnedProcesses([("Backend", exited, None)])
        terminate.assert_not_called()
