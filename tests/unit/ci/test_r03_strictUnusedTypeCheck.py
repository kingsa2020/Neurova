# -*- coding: utf-8 -*-
"""R03：前端 tsconfig 必须固化未使用声明检查，防止清理成果回退。"""
from __future__ import annotations

import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[3]
TSCONFIG = REPO_ROOT / "NeurUI/tsconfig.json"


def testFrontendTsconfigEnforcesNoUnusedLocalsAndParameters():
    config = json.loads(TSCONFIG.read_text(encoding="utf-8"))
    options = config["compilerOptions"]

    assert options.get("noUnusedLocals") is True, "tsconfig 必须开启 noUnusedLocals"
    assert options.get("noUnusedParameters") is True, "tsconfig 必须开启 noUnusedParameters"
