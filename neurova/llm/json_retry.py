# -*- coding: utf-8 -*-
"""LLM JSON 输出重试/降级单源（M5-lite 问句生成与合成共用）。

背景（2026-12-10 试点）：SenseTime 对长出题 prompt 常空返回，Ling 成功率也不稳；
单纯 `max_tokens` 调大不解决。这里统一三件事：
- 同一客户端空内容/非 JSON 时按 ``attemptsPerClient`` 重试；
- 先带 ``response_format={"type": "json_object"}``，失败自动去掉再试；
- 一个客户端耗尽后按顺序降级到下一个客户端；
- 可选 ``validate(text)``：返回 False 视为无效并继续重试。

返回首个通过校验的文本；全部失败返回空串（调用方如实拒绝，不伪造 JSON）。
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable, Iterable, Optional

DEFAULT_TIMEOUT_S = 90.0
DEFAULT_ATTEMPTS_PER_CLIENT = 1


async def chatJsonWithRetry(
    clients: Iterable[Any],
    prompt: str,
    *,
    maxTokens: int = 2000,
    attemptsPerClient: int = DEFAULT_ATTEMPTS_PER_CLIENT,
    timeout: float = DEFAULT_TIMEOUT_S,
    responseFormat: bool = True,
    validate: Optional[Callable[[str], bool]] = None,
) -> str:
    """按顺序尝试客户端，返回首个通过校验的非空文本；全失败返回空串。"""
    attempts = max(1, int(attemptsPerClient))
    formats = (True, False) if responseFormat else (False,)
    for client in clients:
        for useFormat in formats:
            for _ in range(attempts):
                kwargs: dict = {"temperature": 0.0, "max_tokens": maxTokens}
                if useFormat:
                    kwargs["response_format"] = {"type": "json_object"}
                try:
                    resp = await asyncio.wait_for(
                        client.chat([{"role": "user", "content": prompt}], **kwargs),
                        timeout=timeout,
                    )
                except Exception:  # noqa: BLE001 - 单客户端失败继续降级
                    continue
                text = str(getattr(resp, "content", "") or "").strip()
                if not text:
                    continue
                if validate is not None and not validate(text):
                    continue
                return text
    return ""
