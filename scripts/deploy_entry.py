#!/usr/bin/env python3
r"""本机生产部署入口（main 工作树）：v61 后唯一可用启动路径。

    <repo>/.venv/Scripts/python.exe scripts/deploy_entry.py

- 默认以本仓为代码根、`.venv` 为解释器、`E:\Projects\Neurova\data` 为数据根；
- D-24 未显式设置时默认 shadow（观察期）；翻 on/off 用环境变量显式覆盖；
- 旧路径 `E:\Projects\Neurova\start_server.py` 已改为转发到本入口。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = Path(os.environ.get(
    "NEUROVA_DEPLOY_PYTHON", str(ROOT / ".venv" / "Scripts" / "python.exe")))
ENTRY = ROOT / "start_server.py"
if not ENTRY.is_file() or not PYTHON.is_file():
    raise SystemExit("部署入口/解释器缺失: %s / %s" % (ENTRY, PYTHON))
env = os.environ.copy()
env.setdefault("NEUROVA_DATA_DIR", r"E:\Projects\Neurova\data")
env.setdefault("NEUROVA_ONTOLOGY_EVENT_ABOX", "shadow")
raise SystemExit(subprocess.run(
    [str(PYTHON), str(ENTRY), *sys.argv[1:]], cwd=str(ROOT), env=env).returncode)
