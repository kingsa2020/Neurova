# -*- coding: utf-8 -*-
"""LLM 响应 → 文本的单一提取口径（R6）。

``get_multi_model_client().chat()`` 的成功信封是
``{"success": True, "response": LLMResponse}``——``response`` 是**对象**，
不是字符串。历史消费方按"字符串"写（``str(result.get("response") or "")``），
在真模型路径上拿到的是 dataclass repr：判分 JSON 解析失败、执行输出变成
对象字符串。测试注入的假 ``llm_call`` 多返回字符串，于是这层错位只在
live 链路上暴露。

本模块把三种合法形态收成一处：

- chat 信封 ``{"success": bool, "response": ...}``；
- 裸 ``LLMResponse`` / SDK 对象（``.content`` 或 ``.choices[0].message.content``）；
- 裸字符串。

失败信封（``success=False``）返回空串：调用方按"没拿到文本"处理，
不得把错误文本当模型输出继续解析。
"""

from __future__ import annotations

from typing import Any

__all__ = ["responseText"]


def _choicesContent(payload: Any) -> str:
    """OpenAI 风格 ``choices[0].message.content``（dict 或对象两种承载）。"""
    choices = payload.get("choices") if isinstance(payload, dict) else getattr(
        payload, "choices", None
    )
    if not choices:
        return ""
    try:
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else getattr(
            first, "message", None
        )
        if isinstance(message, dict):
            return str(message.get("content") or "")
        if message is not None:
            return str(getattr(message, "content", "") or "")
    except (IndexError, KeyError, TypeError, AttributeError):
        return ""
    return ""


def responseText(response: Any) -> str:
    """把一次 chat 调用的返回值归一为模型输出文本（失败/缺席 ⇒ 空串）。"""
    payload = response
    if isinstance(payload, dict) and "choices" not in payload:
        # Agent.chat/ChatPipeline 结果信封 {"text": ...}（与 multi-model
        # {"success","response"} 信封并存）：先收 text，再按 success/response 解。
        if "text" in payload and "response" not in payload:
            return str(payload.get("text") or "")
        if not payload.get("success", True):
            return ""
        payload = payload.get("response")
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        content = payload.get("content")
        if isinstance(content, str):
            return content
        return _choicesContent(payload)
    content = getattr(payload, "content", None)
    if isinstance(content, str):
        return content
    choicesText = _choicesContent(payload)
    if choicesText:
        return choicesText
    return str(payload)
