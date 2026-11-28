# -*- coding: utf-8 -*-
"""工具进程树清算单点。"""
import os
import sys
from typing import Any, Dict

from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = ["reapToolProcessTree"]


# ════════════════════════════════════════════════════════════════
# U10 exec/ssh 类工具超时清算接线：kill_tree 单源优先，失败降级逐 pid terminate
# ════════════════════════════════════════════════════════════════
# 既有清算走逐 pid terminate 时，子进程再孵化的孙进程会成为孤儿继续占用
# 资源（实测判据见 tests/unit/security/test_exec_reaper_wiring.py）。
# 本文件内所有进程清算点统一收口到 reapToolProcessTree：优先走
# security/process_reaper.kill_tree（Windows CIM BFS + 批量 taskkill +
# 杀后复查；POSIX killpg/信号升级），清算失败才降级原逐 pid terminate
# （行为兼容，不因新路径故障而失去清算能力）。


def _perPidTerminate(pid: int) -> bool:
    """原逻辑降级口：单 pid terminate（Windows taskkill /F；POSIX SIGTERM）。

    只杀单个 pid、不建树、无杀后复查——这是被 kill_tree 替换的旧形态，
    仅在 kill_tree 失败时兜底（教义第 1 条：降级是兜底不是主路）。
    目标已退出视作达成（幂等，与 kill_tree 同一口径）。
    """
    import os as _os
    import signal as _signal
    import subprocess as _subprocess

    try:
        if sys.platform == "win32":
            completed = _subprocess.run(
                ["taskkill", "/F", "/PID", str(int(pid))],
                capture_output=True, timeout=10,
            )
            return completed.returncode == 0
        _os.kill(int(pid), _signal.SIGTERM)
        return True
    except ProcessLookupError:
        return True  # 已退出 = 清算达成
    except (OSError, ValueError) as e:
        logger.warning("逐 pid terminate 降级清算失败 pid=%s: %s", pid, e)
        return False


def reapToolProcessTree(pid: int, grace_seconds: float = 5.0) -> Dict[str, Any]:
    """U10：exec/ssh 类工具的超时清算单点。

    优先 ``security/process_reaper.kill_tree``（按树收割，含孙进程与清算
    窗口期新孵化的树内后代，杀后复查）；返回不全灭或调用异常时，降级原
    逐 pid terminate（行为兼容）。诚实回报清算口径与结果，不把失败改写成
    成功。拒绝清算自身与非法 pid（与 kill_tree 护栏一致，双保险）。
    """
    import os

    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return {"reaped": False, "via": "kill_tree", "reason": f"非法 pid: {pid!r}"}
    if pid <= 0 or pid == os.getpid():
        return {"reaped": False, "via": "kill_tree",
                "reason": f"拒绝清算（非法 pid 或当前进程自身）: {pid}"}
    detail = ""
    try:
        from neurova.security.process_reaper import kill_tree

        outcomes = kill_tree(pid, grace_seconds=grace_seconds)
        if outcomes and all(outcome.ok for outcome in outcomes):
            return {
                "reaped": True,
                "via": "kill_tree",
                "pids": [outcome.pid for outcome in outcomes],
            }
        detail = "; ".join(str(outcome) for outcome in outcomes if not outcome.ok) or \
            "kill_tree 返回空结果"
    except Exception as exc:  # noqa: BLE001 - 清算面故障走降级，不中断工具链
        detail = f"kill_tree 异常: {type(exc).__name__}: {exc}"
    fallbackOk = _perPidTerminate(pid)
    return {
        "reaped": bool(fallbackOk),
        "via": "per_pid_fallback",
        "detail": detail,
    }
