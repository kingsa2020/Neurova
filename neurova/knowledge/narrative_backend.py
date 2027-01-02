# -*- coding: utf-8 -*-
"""知识库叙述层后端开关：默认底座库，显式 off/json 才退回旧 JSON 后端。"""
from __future__ import annotations

import os

# 工单 019a–019b-4b：条目权威已从 knowledge.json 换到底座库，**默认开**。
# 留一个显式回退值（off/json）而不是删掉这条路：搬家是可逆动作，回退步骤见
# docs/specs/2026-09-20-knowledge-foundation-design.md 的开关台账。
NARRATIVE_STORE_ENV = "NEUROVA_KB_NARRATIVE_STORE"
_JSON_BACKEND_VALUES = ("0", "false", "off", "no", "json")


def _narrativeStoreEnabled() -> bool:
    """叙述层权威在不在底座库。默认在——只有显式写 off/json 才退回旧行为。

    默认值翻向 SQLite 之后，"没设过环境变量"和"设成 off"是两件不同的事：
    前者是新常态，后者是一次有意的回退，日志与报错都按后者措辞。
    """
    return (os.environ.get(NARRATIVE_STORE_ENV) or "").strip().lower() not in _JSON_BACKEND_VALUES
