"""UIA 调用必须按线程初始化 COM 公寓（CO_E_NOTINITIALIZED 回归）。

修复教义第 3 条。旧实现只在 comtypes 首次 import 的线程里 CoInitializeEx；工具面
经 asyncio.to_thread 落到任意工作线程，主线程先加载过 comtypes 时，工作线程直接
调 UIA 会抛 `[WinError -2147221008] 尚未调用 CoInitialize`（真机
computer_list_windows 实测）。

本用例用独立子进程固定"主线程已 import comtypes、工作线程首次调 UIA"的形态，
再经真实 UiautomationBackend.list_windows 复现；不 mock 任何 COM 调用。
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

# 子进程等待子墙=90s（见下方 subprocess timeout），父墙必须严格更高：
# Windows 侧 pytest-timeout 走 thread 法，全局 30s 先到会终止整场跑测。
pytestmark = pytest.mark.timeout(120)

PROBE = r'''
import concurrent.futures
import sys

sys.path.insert(0, r"{root}")

import comtypes  # noqa: F401 - 主线程先加载 comtypes（后端启动期同形）

from neurova.computer_use.desktop_uia import UiautomationBackend


def callFromWorker():
    rows = UiautomationBackend().list_windows(3)
    print("WORKER_UIA_OK", len(rows))


with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
    pool.submit(callFromWorker).result()
'''


def test_uiaListWindowsWorksInWorkerThreadAfterComtypesLoadedOnMain():
    """工作线程首次 UIA 调用必须自己把 COM 公寓初始化起来。"""
    if os.name != "nt":
        pytest.skip("UIA 后端只在 Windows 存在")
    proc = subprocess.run(
        [sys.executable, "-c", PROBE.format(root=str(REPO_ROOT))],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=90,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WORKER_UIA_OK" in proc.stdout, proc.stdout
