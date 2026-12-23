# -*- coding: utf-8 -*-
"""M-04 守卫：AGENTS.md §4 的前端 lint 门记载必须与仓内实现/CI 一致。

根因：flat config（NeurUI/eslint.config.js）与 eslint devDependencies 在
2026-11-19 已落地、.cnb.yml 与 GH CI 都以阻塞步跑 `npm run lint:check`，
而权威文件 AGENTS.md §4 仍写“这道门今天跑不起来、不作为验收项”，
贡献者按权威文件会跳过一条 CI 阻塞门。本守卫钉死：
- 实现三件套（config/script/devDependency）存在；
- 两侧 CI 都跑 `npm run lint:check`；
- AGENTS.md 不再声称跑不起来，且明确把 lint:check 与 vue-tsc 写成实跑门。
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def testAgentsMdLintGateClaimMatchesReality():
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    pkg = json.loads((ROOT / "NeurUI" / "package.json").read_text(encoding="utf-8"))

    assert (ROOT / "NeurUI" / "eslint.config.js").is_file(), "eslint flat config 丢失"
    assert "eslint" in pkg["scripts"]["lint:check"], "lint:check 脚本未指向 eslint"
    assert any(k == "eslint" or k.startswith("eslint-") for k in pkg["devDependencies"]), (
        "eslint 不在 devDependencies"
    )
    for rel in (".cnb.yml", ".github/workflows/ci.yml"):
        assert "npm run lint:check" in (ROOT / rel).read_text(encoding="utf-8"), (
            f"{rel} 未把 npm run lint:check 接成阻塞门"
        )

    assert "这道门今天跑不起来" not in agents, "AGENTS.md 仍在声称 eslint 门跑不起来"
    assert "npm run lint:check" in agents, "AGENTS.md §4 未把 lint:check 写成实跑门"
    assert "npx vue-tsc --noEmit" in agents, "AGENTS.md §4 未把 vue-tsc 写成实跑门"

    # OPS-12：人类贡献者入口必须与权威文件/CI 同口径，不得再写「eslint 不可用/不列为验收项」
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    for command in ("npm run lint:check", "npm run test", "npx vue-tsc --noEmit"):
        assert command in contributing, f"CONTRIBUTING.md 测试纪律缺前端实跑门: {command}"
    assert "跑不了" not in contributing, "CONTRIBUTING.md 仍声称 eslint 门跑不了"
    assert "不列为验收项" not in contributing, "CONTRIBUTING.md 仍把 lint 排除在验收项外"
