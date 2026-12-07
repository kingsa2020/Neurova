# -*- coding: utf-8 -*-
"""Console SSE 事件投影（自 console.py 迁出，批次 5 第一刀）。

管线发射器事件 (kind, data) 与 tool_message → 前端 SSE 事件 dict 的纯投影：
无路由、无状态。console.py 保留同名再导出，历史调用方（流式编排与测试的
`console._build_tool_events`）不破。
"""

import json
import re
import typing
from typing import Any

from neurova.api.endpoints.artifacts_api import extract_tool_artifacts
from neurova.core.logger import get_logger

logger = get_logger(__name__)

__all__ = [
    "_build_tool_events",
    "_call_key",
    "_extract_approval_payload",
    "_extract_build_interaction",
    "_extract_plan_update",
    "_result_key_hash",
    "_sse_events_from_emitter_item",
    "_strip_heavy_payload",
]


def _call_key(name: str, arguments: str) -> str:
    """tool_call 去重键规范化（核验轮修复①）。

    流式键源于 LLM 原始 arguments 串，收尾键源于剥离 taskName* 后的 params
    再序列化——两者空格/键序/taskName 有无都会造成假性不同 → flush 重复推送
    同一调用。统一解析后剔除 taskName* 并按 sorted-key 紧凑序列化；解析失败
    回退原串。
    """
    try:
        obj = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
        if isinstance(obj, dict):
            obj = {k: v for k, v in obj.items() if k not in ("taskNameActive", "taskNameComplete")}
            return f"{name}:" + json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception as exc:  # noqa: BLE001 - 非法 JSON 退回原串
        logger.debug("call_key JSON 归一失败，退回原串: %s", exc)
    return f"{name}:{arguments}"


def _sse_events_from_emitter_item(
    item: Any,
    seen_calls: set,
    seen_results: set,
    agent_id: str = "",
    user_id: str = "",
) -> typing.List[dict]:
    """把管线的 (kind, data) 发射器事件转成 0~N 个 SSE 事件 dict。

    - content → chunk；reasoning → reasoning
    - tool_call（loop 原生 {id, function:{name,arguments}}）→ tool_call
    - tool_result（{tool_call_id,name,content}）→ tool_result [+approval_required]
      超长字段脱敏；按 key 去重防止收尾 flush 时重复推送
    """
    try:
        kind, data = item
        if kind == "content":
            text = str(data or "")
            return [{"type": "chunk", "content": text}] if text else []
        if kind == "memory_progress":
            # 实时检索进度（UI 临时显示，不落盘不记录）
            payload = data if isinstance(data, dict) else {}
            return [{"type": "memory_progress", **payload}] if payload else []
        if kind == "reasoning":
            text = str(data or "")
            return [{"type": "reasoning", "content": text}] if text else []
        if kind == "retry":
            # 429 重试/切换倒计时：结构化 payload
            # 直接透传（phase/retry/max_retries/wait_seconds/model/reset…），
            # 前端 i18n 组装文案
            payload = data if isinstance(data, dict) else {}
            return [{"type": "retry", **payload}] if payload else []
        if kind == "upstream_status":
            # 上游静默（网关长时间零字节）：同族控制事件，直接透传结构化 payload
            payload = data if isinstance(data, dict) else {}
            return [{"type": "upstream_status", **payload}] if payload else []
        if kind == "usage":
            # P2-6：run_chat 同任务内读取的本调用真实 usage，直接透传
            payload = data if isinstance(data, dict) else {}
            return [{"type": "usage", **payload}] if payload else []
        if kind == "tool_call":
            fn = (data or {}).get("function") or {}
            name = str(fn.get("name") or "")
            arguments = fn.get("arguments", "{}")
            if not isinstance(arguments, str):
                arguments = json.dumps(arguments, ensure_ascii=False)
            # B3：从 arguments JSON 提取执行摘要（taskNameActive）——前端两条
            # 路径统一读 event.task_name；事件 arguments 同步剔除 taskName*
            # （展示无噪声，且与收尾 flush 事件一致）
            task_name = ""
            clean_args = arguments
            try:
                _args_obj = json.loads(arguments) if isinstance(arguments, str) else (arguments or {})
                if isinstance(_args_obj, dict):
                    task_name = str(_args_obj.get("taskNameActive", "") or "")
                    clean_args = json.dumps(
                        {k: v for k, v in _args_obj.items() if k not in ("taskNameActive", "taskNameComplete")},
                        ensure_ascii=False,
                    )
            except Exception:  # noqa: BLE001 - 提取失败不影响事件本身
                task_name = ""
            key = _call_key(name, arguments)
            if not name or key in seen_calls:
                return []
            seen_calls.add(key)
            event = {"type": "tool_call", "name": name, "arguments": clean_args}
            if task_name:
                event["task_name"] = task_name
            return [event]
        if kind == "tool_result":
            tm = data or {}
            name = str(tm.get("name") or tm.get("tool_name") or "")
            content = tm.get("content", tm.get("result", ""))
            if isinstance(content, dict):
                content = json.dumps(content, ensure_ascii=False)
            content = str(content)
            # 去重 key 必须与收尾 flush（_build_tool_events 路径）共享同一空间：
            # 两边都以"完整 content 的 hash"为 key —— native tool message 的 content
            # 与文本模式条目的 result 同源（base.py 完整保留，不再预截断）。
            # 不用 [:120] 前缀：同一计划 create/mark_step 的渲染文本前缀几乎一致，
            # 前缀去重会把后者的 result 误判为重复（实测缺陷）；精确 hash 两全
            key = f"{name}:{_result_key_hash(content)}"
            if key in seen_results:
                return []
            seen_results.add(key)
            events = [
                {
                    "type": "tool_result",
                    "name": name,
                    "result": _strip_heavy_payload(content)[:2000],
                }
            ]
            approval_payload = _extract_approval_payload(content, {"tool_name": name})
            if approval_payload:
                events.append({"type": "approval_required", **approval_payload})
            build_payload = _extract_build_interaction(content, {"tool_name": name})
            if build_payload:
                events.append({"type": "build_interaction_required", **build_payload})
            # P1-7：update_plan 结果 → plan_update 事件（完整文本上解析）
            plan_payload = _extract_plan_update(content)
            if plan_payload:
                events.append(plan_payload)
            # 产物事件（dock 预览）：在截断前的完整文本上提取 file_path/
            # audio_path/output_ref.path，注册 artifact 并追加结构化事件。
            # 失败只丢增强能力，不影响 tool_result 本体。
            try:
                events.extend(extract_tool_artifacts(name, content, agent_id=agent_id, user_id=user_id))
            except Exception as exc:  # noqa: BLE001
                logger.debug("tool 事件工件提取失败，只丢增强: %s", exc)
            return events
    except Exception:  # noqa: BLE001 - 映射失败丢弃该事件，不中断流
        return []
    return []


def _extract_plan_update(result_text) -> dict:
    """P1-7：update_plan 成功结果 → 独立 plan_update 事件（前端时间轴渲染）。

    非计划结果/失败结果/空 plan → 空 dict（不产生事件）。
    """
    parsed = None
    if isinstance(result_text, dict):
        parsed = result_text
    elif isinstance(result_text, str):
        try:
            candidate = json.loads(result_text)
            if isinstance(candidate, dict):
                parsed = candidate
        except Exception:
            return {}
    if not parsed or parsed.get("success") is not True:
        return {}
    plan = parsed.get("plan")
    if not isinstance(plan, list) or not plan:
        return {}
    clean = [
        {"step": str(item.get("step", "")), "status": str(item.get("status", ""))}
        for item in plan
        if isinstance(item, dict)
    ]
    if not clean:
        return {}
    event = {"type": "plan_update", "plan": clean}
    if parsed.get("explanation"):
        event["explanation"] = str(parsed["explanation"])
    return event


def _extract_build_interaction(result_text, tm: dict) -> dict:
    """ask_user 的 paused 结果 → 前端构建交互面板事件。"""
    parsed = None
    if isinstance(result_text, dict):
        parsed = result_text
    elif isinstance(result_text, str):
        try:
            candidate = json.loads(result_text)
            if isinstance(candidate, dict):
                parsed = candidate
        except Exception:
            return {}
    if not parsed or parsed.get("status") != "paused":
        return {}
    interaction = parsed.get("interaction") or {}
    question = interaction.get("question") or {}
    interaction_id = str(parsed.get("interaction_id") or interaction.get("interaction_id") or "")
    if not interaction_id:
        return {}
    return {
        "build_session_id": str(parsed.get("build_session_id") or ""),
        "interaction_id": interaction_id,
        "question": str(question.get("question") or ""),
        "kind": str(question.get("kind") or "choice"),
        "options": question.get("options") or [],
        "multi": bool(question.get("multi")),
        "allow_custom": bool(question.get("allow_custom")),
        "why": str(question.get("why") or ""),
        "impact": str(question.get("impact") or ""),
        "secret_key": str(question.get("secret_key") or ""),
        "timeout_seconds": int(question.get("timeout_seconds") or 600),
    }


def _extract_approval_payload(result_text, tm: dict) -> dict:
    """
    从工具结果中提取治理 ASK 待审批信息。

    Args:
        result_text: 工具结果（JSON 字符串或原始对象，未截断）
        tm: tool_message 原始条目（兜底取 tool_name）

    Returns:
        非空 dict 表示需要前端弹审批框；空 dict 表示普通结果。
    """
    parsed = None
    if isinstance(result_text, dict):
        parsed = result_text
    elif isinstance(result_text, str):
        try:
            candidate = json.loads(result_text)
            if isinstance(candidate, dict):
                parsed = candidate
        except Exception:
            # 结果可能被上游截断：退化用正则抽取关键字段
            m = re.search(r'"approval_id"\s*:\s*"([^"]+)"', result_text)
            if m and '"pending_approval"' in result_text:
                return {
                    "approval_id": m.group(1),
                    "tool_name": tm.get("tool_name", ""),
                    "params": {},
                    "reason": "",
                }
    if parsed and parsed.get("pending_approval"):
        payload = {
            "approval_id": parsed.get("approval_id"),
            "tool_name": parsed.get("tool_name") or tm.get("tool_name", ""),
            "params": parsed.get("params") or {},
            "reason": parsed.get("error", ""),
            "governance": parsed.get("governance") or {},
            # P1-2a：执行入参指纹尾（审批卡展示，核验批准对象=执行对象）
            "fingerprint_tail": parsed.get("fingerprint_tail") or "",
        }
        # Dreaming 判定面（项 7）：审批单上的建议性提示随事件下发——web 弹窗与
        # 移动审批卡同源消费；查不到/无提示不带键（前端零改动兼容）。
        try:
            from neurova.security.approval_manager import get_approval_manager

            req = get_approval_manager().get_request(str(parsed.get("approval_id") or ""))
            hint = str(((req.metadata or {}).get("dreamingHint")) or "") if req else ""
            if hint:
                payload["dreaming_hint"] = hint
        except Exception as exc:  # noqa: BLE001 - 提示注入失败不影响审批事件本体
            logger.debug("审批事件 dreamingHint 注入失败: %s", exc)
        return payload
    return {}


def _result_key_hash(content: str) -> str:
    """工具结果去重 key 的内容摘要（完整内容精确去重，避免前缀撞车误杀）"""
    import hashlib

    return hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:32]


def _strip_heavy_payload(result_text: str, max_value_len: int = 1000) -> str:
    """替换工具结果中超长的字符串字段值（如截图 base64），避免大对象涌入 SSE。

    非 JSON 文本原样返回；截断统一由调用方的 [:500] 处理。
    """
    try:
        parsed = json.loads(result_text)
    except Exception:
        return result_text
    if isinstance(parsed, dict):
        cleaned = {
            k: (f"<{len(v)} chars omitted>" if isinstance(v, str) and len(v) > max_value_len else v)
            for k, v in parsed.items()
        }
        return json.dumps(cleaned, ensure_ascii=False)
    return result_text


def _build_tool_events(
    tm: dict, agent_id: str = "", user_id: str = ""
) -> typing.List[dict]:
    """把单条 tool_message 转成 0~2 个 SSE 事件 dict。

    - tool_call → {"type": "tool_call", name, arguments}
    - tool_result → {"type": "tool_result", name, result}（超长字段已脱敏）
      命中治理 ASK 待审批时追加 {"type": "approval_required", ...}
      完整文本含产物路径时追加 {"type": "artifact", ...}
    """
    events: typing.List[dict] = []
    if not isinstance(tm, dict):
        return events
    tm_type = tm.get("type", "")
    if tm_type == "tool_call":
        _call_event = {
            "type": "tool_call",
            "name": tm.get("tool_name", ""),
            "arguments": json.dumps(tm.get("params", {}), ensure_ascii=False),
        }
        if tm.get("task_name"):
            _call_event["task_name"] = str(tm["task_name"])
        events.append(_call_event)
    elif tm_type == "tool_result":
        result_text = tm.get("result", "")
        if isinstance(result_text, dict):
            result_text = json.dumps(result_text, ensure_ascii=False)
        result_text = _strip_heavy_payload(str(result_text))
        _result_event = {"type": "tool_result", "name": tm.get("tool_name", ""), "result": result_text[:500]}
        if tm.get("task_name"):
            _result_event["task_name"] = str(tm["task_name"])
        events.append(_result_event)

        # P0 人工确认弹窗: 检测治理 ASK 结果，推送结构化审批事件。
        # 必须在脱敏/截断前的完整文本上解析。
        approval_payload = _extract_approval_payload(result_text, tm)
        if approval_payload:
            events.append({"type": "approval_required", **approval_payload})
        build_payload = _extract_build_interaction(result_text, tm)
        if build_payload:
            events.append({"type": "build_interaction_required", **build_payload})
        # P1-7：update_plan 结果 → plan_update 事件（完整文本上解析）
        plan_payload = _extract_plan_update(result_text)
        if plan_payload:
            events.append(plan_payload)
        # 产物事件：同上，完整文本上提取（脱敏会剥掉 base64 值但保留路径字段；
        # 正则兜底覆盖 [:500] 截断的半截 JSON）
        try:
            events.extend(extract_tool_artifacts(str(tm.get("tool_name", "")), result_text, agent_id=agent_id, user_id=user_id))
        except Exception as exc:  # noqa: BLE001
            logger.debug("结果事件工件提取失败，只丢增强: %s", exc)
    return events
