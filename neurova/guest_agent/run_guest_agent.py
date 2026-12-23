# -*- coding: utf-8 -*-
"""guest-agent 启动入口（Windows Sandbox / 来宾机共用）。

在来宾内运行：`python run_guest_agent.py --host 0.0.0.0 --port 8765 --token <secret>`。
宿主 Windows Sandbox 的映射目录需包含本文件与可导入的 `neurova` 运行时。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 允许 Windows Sandbox 直接挂载仓根（C:\NeurovaRepo）后以绝对路径运行本脚本，
# 不要求来宾预先 pip install neurova。
_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from neurova.guest_agent.server import main  # noqa: E402


if __name__ == "__main__":
    main()
