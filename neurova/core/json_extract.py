# -*- coding: utf-8 -*-
"""LLM 输出 JSON 对象提取单源（审计 §5 JSON 提取冗余收口）。

供 goal_verifier / review / graph_bridge / schema_suggester 共用：
优先取首个 markdown 代码围栏内内容（兼容 ```json 与裸 ```），
否则退化为全文；再取首个 `{` 到末个 `}` 尝试解析为 JSON 对象。
不可信输入/非对象一律 None（调用方自行给出 `parse_ok=False` 或空结果）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Optional

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)


def extractJsonObject(text: Any) -> Optional[Dict[str, Any]]:
    """从 LLM 响应文本提取一个 JSON 对象；失败返回 None（不抛）。"""
    if not text:
        return None
    match = _FENCE_RE.search(str(text))
    raw = match.group(1) if match else str(text)
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(raw[start:end + 1])
    except Exception:  # noqa: BLE001 - LLM 输出不可信
        return None
    return data if isinstance(data, dict) else None
