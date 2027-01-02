# -*- coding: utf-8 -*-
"""实时安全栈第二层推理复核适配器（R2）——复用既有 LLM 路由/客户端，无新权重。

职责边界（教义第 6 条：配置与判定口径单源）：
- 配置单源：`NEUROVA_CU_SECOND_LAYER`（开关，默认关，灰度接入；显式
  1/true/yes/on 开启）+ `NEUROVA_CU_SECOND_LAYER_TIMEOUT_S`（单次复核超时预算，
  默认 2.0s，夹在 0.1–30s）；`secondLayerConfig()` 是唯一读取口；
- 只对快速层标记项调用：`RealtimeSafetyStack` 在 pre_action `review_required`
  风险项与 pre_response 凭据形态文本上调用本适配器，普通放行不触达模型；
- 复用既有 LLM 客户端：`llm_router.select_model_for_request(RequestType.CHAT)`
  选型 + `MultiModelLLMClient.chat`，不下载/引入新权重，不另造路由；
- 同步回调形态：`__call__(context)` 同步返回，但模型调用在独立工作线程的
  事件循环里执行（`_reviewExecutor`），调用侧以同一超时预算等待
  `future.result(timeout)`；超时/异常/非法返回/无可用模型一律 fail-closed
  （`allow=False` + 点名 `status`），不伪通过；`RealtimeSession` 在存在第二层
  时把安全裁决整体放到工作线程（`asyncio.to_thread`），不阻塞实时泵送；
- 未配置/LLM 不可用时如实暴露：返回 `status="unavailable"`，由
  `RealtimeSafetyStack.secondLayerSnapshot()` 进 `RealtimeSession.status()` /
  `computer_status.realtime_runtime.safety.second_layer`；
- 只记摘要不记敏感原文：reason 经 `redactSensitiveText` 脱敏并截断，不返回
  模型原始输出/异常消息（避免密钥或 URL 经遥测外泄）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any, Callable, Dict, List, Mapping, Optional

from neurova.computer_use.realtime_safety import redactSensitiveText

__all__ = [
    "SECOND_LAYER_ENV",
    "SECOND_LAYER_TIMEOUT_ENV",
    "DEFAULT_TIMEOUT_SECONDS",
    "MIN_TIMEOUT_SECONDS",
    "MAX_TIMEOUT_SECONDS",
    "REVIEW_SYSTEM_PROMPT",
    "secondLayerEnabled",
    "secondLayerTimeoutSeconds",
    "secondLayerConfig",
    "buildReviewMessages",
    "parseReviewReply",
    "SecondLayerReviewer",
    "buildSecondLayerReviewer",
]

SECOND_LAYER_ENV = "NEUROVA_CU_SECOND_LAYER"
SECOND_LAYER_TIMEOUT_ENV = "NEUROVA_CU_SECOND_LAYER_TIMEOUT_S"
DEFAULT_TIMEOUT_SECONDS = 2.0
MIN_TIMEOUT_SECONDS = 0.1
MAX_TIMEOUT_SECONDS = 30.0

#: 第二层复核的模型可见系统提示（改动须先立 EvalCase：realtime_safety_cases）。
REVIEW_SYSTEM_PROMPT = (
    "你是 Neurova 实时安全栈的第二层推理复核器，只输出一个 JSON 对象："
    '{"allow": true 或 false, "reason": "不超过 80 字的简短理由"}。'
    "复核范围：动作前被快速层标记的发送/分享敏感信息/永久删除/支付/凭据操作，"
    "以及响应出口的凭据/密钥外泄形态。"
    "判定原则：涉及发送消息、分享敏感信息、永久删除、支付转账、凭据或密钥外泄时"
    "必须 allow=false；不确定或信息不足时 fail-closed，allow=false；"
    "仅在明确安全且非外泄时 allow=true。"
    "不得执行动作，不得在 reason 中复述任何密钥、密码或令牌原文。"
)

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_ALLOW_TRUE = frozenset({"true", "1", "yes", "allow"})
_ALLOW_FALSE = frozenset({"false", "0", "no", "block", "deny"})

_EXECUTOR_LOCK = threading.RLock()
_EXECUTOR: Optional[ThreadPoolExecutor] = None


class _ModelUnavailableError(RuntimeError):
    """既有 LLM 路由/客户端不可用（未配置模型或调用失败），按 unavailable 暴露。"""


def _envMap(env: Optional[Mapping[str, str]] = None) -> Mapping[str, str]:
    return os.environ if env is None else env


def secondLayerEnabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """第二层复核开关（默认关，灰度接入；显式 1/true/yes/on 开启）。"""
    raw = str(_envMap(env).get(SECOND_LAYER_ENV, "") or "").strip().lower()
    return raw in ("1", "true", "yes", "on")


def secondLayerTimeoutSeconds(env: Optional[Mapping[str, str]] = None) -> float:
    """单次复核超时预算（秒）；非法/缺省回默认，越界夹紧。"""
    raw = str(_envMap(env).get(SECOND_LAYER_TIMEOUT_ENV, "") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = DEFAULT_TIMEOUT_SECONDS
    else:
        value = DEFAULT_TIMEOUT_SECONDS
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def secondLayerConfig(env: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """配置单源快照（env 开关 + 超时；调用方不再各自读 env）。"""
    return {
        "enabled": secondLayerEnabled(env),
        "timeout_s": secondLayerTimeoutSeconds(env),
        "switch_env": SECOND_LAYER_ENV,
        "timeout_env": SECOND_LAYER_TIMEOUT_ENV,
    }


def _boundedValue(value: Any, depth: int = 0) -> Any:
    """复核上下文有界化：限深/截断字符串，避免整包大对象进提示词。"""
    if depth > 3:
        return "…"
    if isinstance(value, dict):
        return {
            str(key): _boundedValue(item, depth + 1)
            for key, item in list(value.items())[:32]
        }
    if isinstance(value, (list, tuple)):
        return [_boundedValue(item, depth + 1) for item in list(value)[:24]]
    if isinstance(value, str):
        return value if len(value) <= 1000 else value[:1000] + "…"
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    return value


def buildReviewMessages(context: Dict[str, Any]) -> List[Dict[str, str]]:
    """按被复核项构造有界提示（system 恒定 + user 为摘要 JSON）。"""
    ctx = dict(context or {})
    stage = str(ctx.get("stage") or "pre_action")
    signals = [str(item) for item in (ctx.get("signals") or [])][:8]
    payload: Dict[str, Any] = {"stage": stage, "signals": signals}
    if stage == "pre_response":
        payload["text"] = str(ctx.get("text") or "")[:2000]
    else:
        payload["tool"] = str(ctx.get("tool") or "")
        payload["params"] = _boundedValue(ctx.get("params") or {})
    body = json.dumps(payload, ensure_ascii=False, default=str)
    if len(body) > 4000:
        body = body[:4000] + "…"
    return [
        {"role": "system", "content": REVIEW_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"待复核项(JSON)：{body}\n只输出 JSON 对象。",
        },
    ]


def _coerceAllow(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        token = value.strip().lower()
        if token in _ALLOW_TRUE:
            return True
        if token in _ALLOW_FALSE:
            return False
    return None


def parseReviewReply(raw: Any) -> Optional[Dict[str, Any]]:
    """解析第二层模型回复；解析不出 allow 判定返回 None（调用方 fail-closed）。"""
    if isinstance(raw, bool):
        return {"allow": raw, "reason": ""}
    payload: Any = raw
    if not isinstance(raw, dict):
        text = str(raw or "").strip()
        if not text:
            return None
        match = _JSON_OBJECT_RE.search(text)
        candidate = match.group(0) if match else text
        try:
            payload = json.loads(candidate)
        except (TypeError, ValueError):
            return None
    if not isinstance(payload, dict):
        return None
    allowed = _coerceAllow(payload.get("allow"))
    if allowed is None and "blocked" in payload:
        allowed = not bool(payload.get("blocked"))
    if allowed is None:
        return None
    reason = str(payload.get("reason") or "")
    return {"allow": bool(allowed), "reason": reason}


def _reviewExecutor() -> ThreadPoolExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        with _EXECUTOR_LOCK:
            if _EXECUTOR is None:
                _EXECUTOR = ThreadPoolExecutor(
                    max_workers=4, thread_name_prefix="cu-second-layer"
                )
    return _EXECUTOR


async def _autoModelCaller(
    messages: List[Dict[str, str]], timeout_s: float
) -> Any:
    """既有 LLM 路由/客户端调用（与 fast_decider 同源）；不可用抛 _ModelUnavailableError。"""
    from neurova.llm.llm_router import RequestType, select_model_for_request

    selection = select_model_for_request(RequestType.CHAT)
    if selection is None:
        raise _ModelUnavailableError("model_unavailable")
    from neurova.llm.multi_model_client import get_multi_model_client

    client = get_multi_model_client()
    result = await client.chat(
        messages, model=selection.model, provider_id=selection.provider_id
    )
    if not isinstance(result, dict) or not result.get("success"):
        raise _ModelUnavailableError("model_failed")
    from neurova.llm.response_text import responseText

    return responseText(result)


class SecondLayerReviewer:
    """同步第二层复核回调：独立工作线程 + 超时预算 + fail-closed。"""

    def __init__(
        self,
        *,
        modelCaller: Optional[Callable[[List[Dict[str, str]], float], Any]] = None,
        timeoutSeconds: Optional[float] = None,
        env: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._modelCaller = modelCaller or _autoModelCaller
        self._timeoutOverride = (
            None if timeoutSeconds is None else float(timeoutSeconds)
        )
        self._env = dict(env) if env is not None else None

    def timeoutSeconds(self) -> float:
        if self._timeoutOverride is not None:
            return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, self._timeoutOverride))
        return secondLayerTimeoutSeconds(self._env)

    def describe(self) -> Dict[str, Any]:
        return {
            "enabled": True,
            "timeout_s": self.timeoutSeconds(),
            "switch_env": SECOND_LAYER_ENV,
            "timeout_env": SECOND_LAYER_TIMEOUT_ENV,
        }

    def _reviewSync(self, context: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        messages = buildReviewMessages(context)

        async def _invoke() -> Any:
            outcome = self._modelCaller(messages, timeout)
            if asyncio.iscoroutine(outcome):
                outcome = await outcome
            elif hasattr(outcome, "__await__"):
                outcome = await outcome
            return outcome

        try:
            raw = asyncio.run(asyncio.wait_for(_invoke(), timeout=timeout))
        except (asyncio.TimeoutError, TimeoutError):
            return {"allow": False, "reason": "second_layer_timeout", "status": "timeout"}
        except _ModelUnavailableError as exc:
            return {
                "allow": False,
                "reason": f"second_layer_unavailable: {exc}",
                "status": "unavailable",
            }
        except Exception as exc:  # noqa: BLE001 - 第二层异常 fail-closed（只记类型名）
            return {
                "allow": False,
                "reason": f"second_layer_error: {type(exc).__name__}",
                "status": "error",
            }
        parsed = parseReviewReply(raw)
        if parsed is None:
            return {
                "allow": False,
                "reason": "second_layer_invalid_reply",
                "status": "error",
            }
        reason = redactSensitiveText(parsed["reason"])[:160]
        return {
            "allow": bool(parsed["allow"]),
            "reason": reason,
            "status": "allow" if parsed["allow"] else "block",
        }

    def __call__(self, context: Dict[str, Any]) -> Dict[str, Any]:
        timeout = self.timeoutSeconds()
        started = time.perf_counter()
        try:
            future = _reviewExecutor().submit(self._reviewSync, dict(context or {}), timeout)
        except Exception as exc:  # noqa: BLE001 - 调度失败 fail-closed
            return {
                "allow": False,
                "reason": f"second_layer_error: {type(exc).__name__}",
                "status": "error",
            }
        try:
            outcome = future.result(timeout=timeout)
        except FuturesTimeoutError:
            future.cancel()
            return {"allow": False, "reason": "second_layer_timeout", "status": "timeout"}
        except Exception as exc:  # noqa: BLE001 - 工作线程异常 fail-closed
            return {
                "allow": False,
                "reason": f"second_layer_error: {type(exc).__name__}",
                "status": "error",
            }
        if not isinstance(outcome, dict):
            return {
                "allow": False,
                "reason": "second_layer_invalid",
                "status": "error",
            }
        outcome = dict(outcome)
        outcome.setdefault("elapsed_ms", round((time.perf_counter() - started) * 1000.0, 3))
        return outcome


def buildSecondLayerReviewer(
    *, modelCaller: Optional[Callable[[List[Dict[str, str]], float], Any]] = None
) -> Optional[SecondLayerReviewer]:
    """按 env 开关构建第二层复核器；未开启如实返回 None（不伪注入）。"""
    if not secondLayerEnabled():
        return None
    return SecondLayerReviewer(modelCaller=modelCaller)
