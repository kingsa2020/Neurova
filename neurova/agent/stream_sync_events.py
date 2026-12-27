# -*- coding: utf-8 -*-
"""主 Agent 流式过程的 Session Sync 事件投影（Web 实时观察面）。

渠道出站 sink 只消费正文；思考、工具与正文增量经本模块投影为既有
`EventType.AGENT_THINKING / AGENT_TOOL_CALL / AGENT_TOOL_RESULT /
AGENT_STREAM_CHUNK` 事件广播给会话订阅者。工具载荷统一过隐私门控，
不因观察面新增第二套出口口径。
"""
from __future__ import annotations

import json
from typing import Any, Dict, Optional


def _cleanArguments(raw: Any) -> tuple[str, str]:
    """归一 arguments 为字符串并摘出 taskNameActive（与 SSE 投影同形）。"""
    if isinstance(raw, str):
        arguments = raw
    else:
        try:
            arguments = json.dumps(raw if raw is not None else {}, ensure_ascii=False)
        except (TypeError, ValueError):
            arguments = "{}"
    task_name = ""
    clean_args = arguments
    try:
        parsed = json.loads(arguments)
        if isinstance(parsed, dict):
            task_name = str(parsed.get("taskNameActive", "") or "")
            clean_args = json.dumps(
                {k: v for k, v in parsed.items()
                 if k not in ("taskNameActive", "taskNameComplete")},
                ensure_ascii=False,
            )
    except (TypeError, ValueError):
        task_name = ""
    return clean_args, task_name


def _redactPayload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """复用渠道出口隐私门控：params/arguments 中的敏感键打码。"""
    from neurova.security.privacy_gate import redact_tool_messages_for_channel

    redacted = redact_tool_messages_for_channel([payload])
    return redacted[0] if redacted else payload


def _stripHeavyPayload(text: str, maxValueLen: int = 1000) -> str:
    """超长字符串字段替换为长度占位，避免截图等大对象涌入事件流。"""
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return text
    if isinstance(parsed, dict):
        cleaned = {
            k: (f"<{len(v)} chars omitted>" if isinstance(v, str) and len(v) > maxValueLen else v)
            for k, v in parsed.items()
        }
        return json.dumps(cleaned, ensure_ascii=False)
    return text


def buildToolCallPayload(data: Any) -> Optional[Dict[str, Any]]:
    """loop 原生 tool_call 事件 → SSE 同形载荷（name/arguments/task_name）。"""
    if not isinstance(data, dict):
        return None
    fn = data.get("function") if isinstance(data.get("function"), dict) else {}
    name = str(fn.get("name") or data.get("name") or data.get("tool_name") or "").strip()
    if not name:
        return None
    raw_args = fn.get("arguments", data.get("arguments", data.get("params", "{}")))
    arguments, task_name = _cleanArguments(raw_args)
    payload: Dict[str, Any] = {"type": "tool_call", "name": name, "arguments": arguments}
    if task_name:
        payload["task_name"] = task_name
    return _redactPayload(payload)


def buildToolResultPayload(data: Any) -> Optional[Dict[str, Any]]:
    """loop 原生 tool_result 事件 → SSE 同形载荷（name/result）。"""
    if not isinstance(data, dict):
        return None
    name = str(data.get("name") or data.get("tool_name") or "").strip()
    if not name:
        return None
    content = data.get("content", data.get("result", ""))
    if isinstance(content, (dict, list)):
        try:
            content = json.dumps(content, ensure_ascii=False)
        except (TypeError, ValueError):
            content = str(content)
    text = _stripHeavyPayload(str(content or ""))
    payload: Dict[str, Any] = {"type": "tool_result", "name": name, "result": text[:2000]}
    task_name = str(data.get("task_name") or "").strip()
    if task_name:
        payload["task_name"] = task_name
    return _redactPayload(payload)
