# -*- coding: utf-8 -*-
"""可选外部验证器接口（AS-7）——前后帧 → effect/stop 概率，默认关、fail-soft。

不打包任何权重/GPU 服务：只定义可插拔契约：
- Python 可调用：`verifier(before, after, context) -> {"effect": ..., "confidence": ...}`
- HTTP JSON：`NEUROVA_CU_VERIFIER_URL`，POST `schema=neurova.cu.verify.v1`，
  body 携带 `action/tool/params/before/after`（PNG base64），响应同上；
  `NEUROVA_CU_VERIFIER_TIMEOUT_S` 控超时（默认 1.0s）。
超时/异常/非法输出/低置信度一律返回 None 或交回确定性差分，绝不阻断主流程。
"""
from __future__ import annotations

import base64
import json
import os
import urllib.request
from typing import Any, Callable, Dict, Optional

__all__ = [
    "VERIFIER_URL_ENV",
    "VERIFIER_TIMEOUT_ENV",
    "VERIFIER_SCHEMA",
    "VERIFIER_MIN_CONFIDENCE",
    "verifierEnabled",
    "normalizeVerifierResult",
    "verifyStepEffect",
]

VERIFIER_URL_ENV = "NEUROVA_CU_VERIFIER_URL"
VERIFIER_TIMEOUT_ENV = "NEUROVA_CU_VERIFIER_TIMEOUT_S"
VERIFIER_TOKEN_ENV = "NEUROVA_CU_VERIFIER_TOKEN"
VERIFIER_SCHEMA = "neurova.cu.verify.v1"
VERIFIER_MIN_CONFIDENCE = 0.5
DEFAULT_TIMEOUT_S = 1.0

_VERDICT_MAP = {
    "effect": "effect",
    "changed": "effect",
    "stop": "stop",
    "noop": "noop",
    "no_change": "noop",
    "unknown": "unknown",
}


def verifierEnabled() -> bool:
    return bool(str(os.environ.get(VERIFIER_URL_ENV, "") or "").strip())


def _timeoutSeconds() -> float:
    raw = os.environ.get(VERIFIER_TIMEOUT_ENV)
    if raw is not None and str(raw).strip():
        try:
            value = float(raw)
            if value > 0:
                return min(value, 10.0)
        except ValueError:
            pass
    return DEFAULT_TIMEOUT_S


def normalizeVerifierResult(raw: Any) -> Optional[Dict[str, Any]]:
    """校验并归一验证器输出；任何越界/缺字段/非数值一律 None（fail-soft）。"""
    if not isinstance(raw, dict):
        return None
    token = raw.get("verdict")
    if token is None:
        token = raw.get("effect")
    verdict = _VERDICT_MAP.get(str(token or "").strip().lower())
    if verdict is None:
        return None
    confidence = raw.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return None
    try:
        confidenceValue = float(confidence)
    except (TypeError, ValueError):
        return None
    if confidenceValue != confidenceValue:  # NaN
        return None
    confidenceValue = max(0.0, min(1.0, confidenceValue))
    return {"verdict": verdict, "confidence": confidenceValue}


def _framePayload(frame: Any) -> Optional[Dict[str, str]]:
    if frame is None:
        return None
    try:
        if isinstance(frame, (bytes, bytearray, memoryview)):
            raw = bytes(frame)
        else:
            from neurova.computer_use import evidence_frames

            raw = evidence_frames.encodeRgbPng(frame)
            if not raw:
                return None
        return {"mime": "image/png", "base64": base64.b64encode(raw).decode("ascii")}
    except Exception:  # noqa: BLE001 - 帧编码失败按不可用
        return None


def _httpVerify(
    url: str, payload: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    token = str(os.environ.get(VERIFIER_TOKEN_ENV, "") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_timeoutSeconds()) as response:
        body = response.read()
    parsed = json.loads(body.decode("utf-8") if isinstance(body, (bytes, bytearray)) else str(body))
    return normalizeVerifierResult(parsed)


def verifyStepEffect(
    step: Any,
    beforeFrame: Any,
    afterFrame: Any,
    *,
    verifier: Optional[Callable[..., Any]] = None,
) -> Optional[Dict[str, Any]]:
    """调用配置的可选验证器；未配置返回 None，任何错误 fail-soft 返回 None。"""
    action = str(getattr(step, "action", "") or "")
    tool = str(getattr(step, "tool", "") or "")
    params = getattr(step, "params", None) or {}
    if not isinstance(params, dict):
        params = {}
    context = {"action": action, "tool": tool, "params": params}
    if callable(verifier):
        try:
            return normalizeVerifierResult(verifier(beforeFrame, afterFrame, context))
        except Exception:  # noqa: BLE001 - 验证器异常/超时回退确定性路径
            return None
    url = str(os.environ.get(VERIFIER_URL_ENV, "") or "").strip()
    if not url:
        return None
    payload = {
        "schema": VERIFIER_SCHEMA,
        "action": action,
        "tool": tool,
        "params": params,
        "before": _framePayload(beforeFrame),
        "after": _framePayload(afterFrame),
    }
    try:
        return _httpVerify(url, payload)
    except Exception:  # noqa: BLE001 - HTTP/超时/非法 JSON 一律 fail-soft
        return None
