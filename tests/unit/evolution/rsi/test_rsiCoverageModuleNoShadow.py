# -*- coding: utf-8 -*-
"""RSI 目录模块名不得遮蔽第三方 `coverage` 包。

`survival_probe.py` / `shadow_verify.py` 以脚本路径启动子进程时，Python 会把
脚本所在目录（`neurova/evolution/rsi`）放到 `sys.path[0]`。该目录下的
`coverage.py` 因而会遮蔽 site-packages 里的 `coverage` 包——funasr 导入链上的
numba 执行 `class NumbaTracer(coverage.types.Tracer)` 即抛
`AttributeError: module 'coverage' has no attribute 'types'`，FunASR 初始化
失败进入启动日志 ERROR → RSI 世代门禁 G0 恒拒。
"""

import subprocess
import sys
from pathlib import Path

RSI_DIR = Path(__file__).resolve().parents[4] / "neurova" / "evolution" / "rsi"


def test_rsiModuleDir_doesNotShadowThirdPartyCoverage():
    """复现探针子进程的 sys.path 形态：rsi 目录在首位时仍解析到真 coverage 包。"""
    probe = (
        "import sys; sys.path.insert(0, r); "
        "import coverage; "
        "assert hasattr(coverage, 'types'), 'shadowed: ' + str(getattr(coverage, '__file__', '')); "
        "print(coverage.__file__)"
    )
    out = subprocess.run(
        [sys.executable, "-c", f"r={str(RSI_DIR)!r}; {probe}"],
        capture_output=True, text=True, timeout=60,
    )
    assert out.returncode == 0, out.stderr
    resolved = Path(out.stdout.strip().splitlines()[-1]).resolve()
    assert resolved.parent != RSI_DIR, (
        f"rsi 目录内模块遮蔽了第三方 coverage 包: {resolved}"
    )


def test_rsiDir_containsNoCoverageModule():
    """目录内不存在名为 coverage 的顶层模块（防改名回退）。"""
    assert not (RSI_DIR / "coverage.py").exists()
