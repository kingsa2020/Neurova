# -*- coding: utf-8 -*-
"""§4.1/§6-312 收口守卫：`neurova/collaborate/` 旧岛与旧调度器整体退役后的现状。

历史：`neurova/collaborate/` 的模板/编排死档已先退役；本轮 §4.1 将最后一条在役链
`workflow/scheduler.py::AgentScheduler` 迁入 `neurova/agent/scheduler.py::TaskScheduler`
并删除整座包。本档钉住三件事：
① 旧包目录/模块已不在树内，且生产侧零引用（防复活）；
② 现役统一调度器可在干净子进程独立导入（替代原「死岛不挂在启动路径」的探针）；
③ 扫描口自身有判别力（对现役调度器引用面报非零）。
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import ast_scan

PROJECT_ROOT = Path(__file__).resolve().parents[3]
NEUROVA_ROOT = PROJECT_ROOT / "neurova"
LEGACY_PACKAGE_DIR = NEUROVA_ROOT / "collaborate"
RETIRED_MODULES = (
    "neurova.collaborate",
    "neurova.collaborate.models",
    "neurova.collaborate.template",
    "neurova.collaborate.workflow",
    "neurova.collaborate.workflow.models",
    "neurova.collaborate.workflow.orchestrator",
    "neurova.collaborate.workflow.scheduler",
)

_PROBE = (
    "import sys, json\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "import neurova.agent.scheduler as s\n"
    "loaded = sorted(m for m in sys.modules if m.startswith('neurova.collaborate'))\n"
    "print(json.dumps({'live': s.TaskScheduler.__module__, 'legacy': loaded}))\n"
)

ISLAND_PROBE_WALL_S = 120
pytestmark = pytest.mark.timeout(ISLAND_PROBE_WALL_S + 60)


def _probeAgentSchedulerImport():
    proc = subprocess.run(
        [sys.executable, "-c", _PROBE, str(PROJECT_ROOT)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        cwd=str(PROJECT_ROOT), timeout=ISLAND_PROBE_WALL_S,
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
    )
    tail = (proc.stdout or "").strip().splitlines()
    assert tail, (
        "探针没交出读数（退码 %s，stderr 前 200 字：%s）"
        % (proc.returncode, (proc.stderr or "")[:200])
    )
    return json.loads(tail[-1])


class TestLegacyCollaborateIslandRetired:
    def test_packageDirectoryHasNoPythonModules(self):
        pyFiles = ast_scan.filesUnder(NEUROVA_ROOT, ".py")
        assert len(pyFiles) > 500, f"扫描面现读 {len(pyFiles)} 档（根写错时零命中不算干净）"
        leftovers = sorted(
            p.relative_to(PROJECT_ROOT).as_posix()
            for p in pyFiles
            if "collaborate" in p.relative_to(NEUROVA_ROOT).parts
        )
        assert not leftovers, f"旧 collaborate 包仍有 Python 模块：{leftovers}"

    def test_legacyModulesAbsentFromSysModulesOnLiveImport(self):
        reading = _probeAgentSchedulerImport()
        assert reading["live"] == "neurova.agent.scheduler", reading
        assert reading["legacy"] == [], f"统一调度器导入路径又拖起了旧岛：{reading['legacy']}"

    def test_noProductionImporterOfRetiredModules(self):
        offenders = []
        for mod in RETIRED_MODULES:
            for path, lineno, kind in ast_scan.importersOfModule(PROJECT_ROOT / "neurova", mod):
                offenders.append("%s → %s:%s（取法 %s）" % (mod, path, lineno, kind))
        assert not offenders, (
            "旧 collaborate 模块已删却仍有生产侧 import：\n  " + "\n  ".join(offenders)
        )

    def test_importScannerFaceIsNotNarrowed(self):
        live = ast_scan.importersOfModule(PROJECT_ROOT / "neurova", "neurova.agent.scheduler")
        assert len(live) >= 2, (
            "同一个取数口对现役统一调度器只报 %d 处引用（应为 ≥2）——扫描面自己坏了"
            % len(live)
        )
