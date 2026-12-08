# -*- coding: utf-8 -*-
r"""自定义 NSIS 模板必须跟上 bundler ≥2.12 的宏布局。

为什么要有本守卫（实测断裂）：2026-11-23 依赖升级把 @tauri-apps/cli 从
2.11.4 提到 2.12.6（f0de90aec），bundler 的 utils.nsh（CheckIfAppIsRunning）
随之改用 Win\RestartManager.nsh 的宏（StartSession/RegisterFile/EndSession），
标准模板自带 `!include "Win\\RestartManager.nsh"`；本仓自定义模板按旧布局
编写、缺这一行，makensis 报「macro named RestartManager_StartSession not
found」在最后一步硬失败（beta14 是升级前最后一次出包，1.0.0 首打即暴露）。

判据：模板 include 了 utils.nsh（bundler 2.12+ 布局）就必须同时 include
Win\RestartManager.nsh——两者是同一版 bundler 的配套 include，拆开即不可编译。
"""
from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[3]
_NSI = _REPO / "NeurUI" / "src-tauri" / "nsis" / "installer.nsi"


def _includes() -> list[str]:
    return re.findall(r'^!\s*include\s+"([^"]+)"', _NSI.read_text(encoding="utf-8"), re.M)


def testUtilsLayoutCarriesRestartManagerInclude():
    """include utils.nsh 的模板必须配套 include Win\\RestartManager.nsh。"""
    includes = _includes()
    assert "utils.nsh" in includes, (
        "模板未 include utils.nsh：本守卫针对 bundler ≥2.12 布局，若上游又变请同步核对该 include"
    )
    assert "Win\\RestartManager.nsh" in includes, (
        "模板缺 Win\\RestartManager.nsh——bundler ≥2.12 的 utils.nsh 依赖其宏"
        "（CheckIfAppIsRunning），缺它 makensis 报 RestartManager_StartSession not found"
    )