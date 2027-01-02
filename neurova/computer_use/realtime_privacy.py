# -*- coding: utf-8 -*-
"""R4 安全标记最小保留摘要（只存摘要/哈希，不存原文/像素）。

安全标记触发（blocked/review_required/second_layer）时，审计行在既有
`desktop_audit` 摘要字段之外追加 `retention` 块：
- `transcript`：近期用户/助手轮次摘要（turns/chars/sha256；不存原文）；
- `screen_text`：屏幕文本摘要（来源优先 `noteScreenText`，否则对最新帧做本地 OCR
  仅取字符数/块数/置信度/sha256；OCR 失败/超时/关闭如实点名原因）；
- `screen`：最新帧元数据摘要（seq/宽高/bytes/sha256；不存像素）；
- `action`：动作参数键名 + sha256（pre_response 为响应文本 chars/sha256）；
- `policy`：`{raw_text: False, raw_pixels: False, digest: "sha256"}`。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
from typing import Any, Dict, List, Mapping, Optional

__all__ = [
    "SCREEN_TEXT_OCR_ENV",
    "SCREEN_TEXT_OCR_TIMEOUT_S",
    "RETENTION_POLICY",
    "summarizeText",
    "summarizeTranscript",
    "summarizeActionParams",
    "summarizeScreenText",
    "screenTextOcrEnabled",
    "ocrScreenTextSummary",
]

SCREEN_TEXT_OCR_ENV = "NEUROVA_CU_REALTIME_SCREEN_TEXT_OCR"
SCREEN_TEXT_OCR_TIMEOUT_S = 3.0
SCREEN_TEXT_OCR_MAX_EDGE = 512
RETENTION_POLICY = {"raw_text": False, "raw_pixels": False, "digest": "sha256"}

_OCR_CACHE_MAX = 16


def _sha256(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8", errors="replace")).hexdigest()


def summarizeText(text: Any) -> Dict[str, Any]:
    raw = str(text or "")
    if not raw:
        return {"chars": 0, "sha256": ""}
    return {"chars": len(raw), "sha256": _sha256(raw)}


def summarizeTranscript(entries: Any) -> Dict[str, Any]:
    items: List[Dict[str, str]] = []
    total = 0
    for entry in entries or ():
        if isinstance(entry, dict):
            role = str(entry.get("role") or "")
            text = str(entry.get("text") or "")
        else:
            role, text = "", str(entry or "")
        if not text:
            continue
        items.append({"role": role, "text": text})
        total += len(text)
    if not items:
        return {"turns": 0, "chars": 0, "sha256": ""}
    canonical = json.dumps(items, ensure_ascii=False, sort_keys=True)
    return {"turns": len(items), "chars": total, "sha256": _sha256(canonical)}


def summarizeActionParams(tool: Any, params: Any) -> Dict[str, Any]:
    safe = dict(params or {}) if isinstance(params, dict) else {}
    canonical = json.dumps(safe, sort_keys=True, ensure_ascii=False, default=str)
    return {
        "kind": "action",
        "tool": str(tool or ""),
        "params_keys": sorted(str(key) for key in safe.keys()),
        "params_sha256": _sha256(canonical),
    }


def summarizeScreenText(
    text: Any,
    *,
    source: str = "screen",
    engine: str = "",
    blocks: Optional[int] = None,
    confidence: Optional[float] = None,
) -> Dict[str, Any]:
    raw = str(text or "")
    out: Dict[str, Any] = {
        "available": True,
        "source": str(source or "screen"),
        "chars": len(raw),
        "sha256": _sha256(raw) if raw else "",
    }
    if engine:
        out["engine"] = str(engine)
    if blocks is not None:
        try:
            out["blocks"] = int(blocks)
        except (TypeError, ValueError):
            pass
    if confidence is not None:
        try:
            out["confidence"] = round(float(confidence), 4)
        except (TypeError, ValueError):
            pass
    return out


def screenTextOcrEnabled(env: Optional[Mapping[str, str]] = None) -> bool:
    envMap = os.environ if env is None else env
    raw = str(envMap.get(SCREEN_TEXT_OCR_ENV, "") or "").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _prepareOcrImage(payload: bytes) -> Optional[bytes]:
    """解码帧并按上限降采样为内存 JPEG（纯内存；不可解码返回 None）。"""
    if not payload:
        return None
    try:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as image:
            frame = image.convert("RGB")
        if max(frame.size) > SCREEN_TEXT_OCR_MAX_EDGE:
            ratio = SCREEN_TEXT_OCR_MAX_EDGE / max(frame.size)
            frame = frame.resize((
                max(1, int(frame.size[0] * ratio)),
                max(1, int(frame.size[1] * ratio)),
            ))
        buf = io.BytesIO()
        frame.save(buf, format="JPEG", quality=70)
        return buf.getvalue()
    except Exception:  # noqa: BLE001 - 不可解码按无法 OCR（不加载引擎）
        return None


def ocrScreenTextSummary(
    payload: Optional[bytes],
    *,
    cache: Optional[Dict[str, Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    timeoutSeconds: float = SCREEN_TEXT_OCR_TIMEOUT_S,
) -> Dict[str, Any]:
    """对最新帧做本地 OCR 并只返回摘要；失败/超时/关闭如实返回原因。"""
    if not screenTextOcrEnabled(env):
        return {"available": False, "reason": "ocr_disabled"}
    data = bytes(payload or b"")
    if not data:
        return {"available": False, "reason": "no_frame"}
    frameSha = hashlib.sha256(data).hexdigest()
    if isinstance(cache, dict) and frameSha in cache:
        return dict(cache[frameSha])
    ocrBytes = _prepareOcrImage(data)
    if ocrBytes is None:
        return {"available": False, "reason": "frame_not_decodable"}

    resultBox: Dict[str, Any] = {}

    def _worker() -> None:
        try:
            from neurova.computer_use import screen_ocr

            resultBox["result"] = screen_ocr.recognizeScreen(ocrBytes)
        except Exception as exc:  # noqa: BLE001 - OCR 失败交给调用方如实点名
            resultBox["error"] = exc

    thread = threading.Thread(
        target=_worker, name="neurova-screen-text-ocr", daemon=True,
    )
    thread.start()
    thread.join(max(0.05, float(timeoutSeconds)))
    if thread.is_alive():
        return {"available": False, "reason": "ocr_timeout"}
    if "error" in resultBox:
        exc = resultBox["error"]
        code = str(getattr(exc, "code", "") or "ocr_failed")
        if code not in ("ocr_unavailable", "ocr_blocks_unavailable", "ocr_failed"):
            code = "ocr_failed"
        return {"available": False, "reason": code}
    result = resultBox.get("result") if isinstance(resultBox.get("result"), dict) else {}
    text = str(result.get("text") or "")
    blocks = result.get("blocks") if isinstance(result.get("blocks"), list) else []
    summary = summarizeScreenText(
        text,
        source="ocr_latest_frame",
        engine=str(result.get("engine") or ""),
        blocks=len(blocks),
        confidence=result.get("confidence"),
    )
    if isinstance(cache, dict):
        cache[frameSha] = dict(summary)
        if len(cache) > _OCR_CACHE_MAX:
            for key in list(cache.keys())[: len(cache) - _OCR_CACHE_MAX]:
                cache.pop(key, None)
    return summary
