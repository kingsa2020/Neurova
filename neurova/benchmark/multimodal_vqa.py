# -*- coding: utf-8 -*-
"""V16 图像语义 VQA 执行器：本地 OCR 优先，LLMRouter 视觉模型兜底。

fixture 两类：文字编号图（OCR 可直接读出）与图形计数图（无文字，需语义
理解）。执行器先跑本地 OCR：问题要读图中文字且 OCR 有结果/置信度够时直接
返回（零 LLM 成本）；OCR 无结果/不够或不适用时，才用
`LLMRouter.select_model_for_request(IMAGE_UNDERSTANDING)` 选视觉模型，经
`MultiModelLLMClient.chat` 传 OpenAI image_url 切片真调用。无视觉模型/配置
或显式 `NEUROVA_MULTIMODAL_EXECUTOR=off` 时不注册，不伪造分数。
"""
from __future__ import annotations

import asyncio
import importlib.util
import io
import os
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

ENV_EXECUTOR = "NEUROVA_MULTIMODAL_EXECUTOR"
_VQA_MARKER = re.compile(r"\[vqa:([A-Za-z0-9_-]+)\]")

#: fixtureId -> question/gold/shapes；shapes = ((kind, color, count), ...)
VQA_FIXTURES: Tuple[Dict[str, Any], ...] = (
    {"id": "vqa", "question": "图中有几个红色圆形？只回答阿拉伯数字。",
     "gold": "3", "shapes": (("circle", "red", 3),)},
    {"id": "vqb", "question": "图中有几个蓝色正方形？只回答阿拉伯数字。",
     "gold": "2", "shapes": (("square", "blue", 2),)},
    {"id": "vqc", "question": "图中有几个绿色三角形？只回答阿拉伯数字。",
     "gold": "4", "shapes": (("triangle", "green", 4),)},
    {"id": "vqd", "question": "图中有几个黄色圆形？只回答阿拉伯数字。",
     "gold": "1", "shapes": (("circle", "yellow", 1),)},
    {"id": "vqe", "question": "图中有几个红色正方形？只回答阿拉伯数字。",
     "gold": "5", "shapes": (("square", "red", 5),)},
    {"id": "vqf", "question": "图中有几个绿色圆形？只回答阿拉伯数字。",
     "gold": "2", "shapes": (("circle", "green", 2),)},
    {"id": "vqg", "question": "图中有几个蓝色三角形？只回答阿拉伯数字。",
     "gold": "3", "shapes": (("triangle", "blue", 3),)},
    {"id": "vqh", "question": "图中有几个黄色正方形？只回答阿拉伯数字。",
     "gold": "4", "shapes": (("square", "yellow", 4),)},
    {"id": "vqi", "question": "图中有几个蓝色圆形？只回答阿拉伯数字。",
     "gold": "1", "shapes": (("circle", "blue", 1),)},
    {"id": "vqj", "question": "图中有几个黄色三角形？只回答阿拉伯数字。",
     "gold": "3", "shapes": (("triangle", "yellow", 3),)},
    {"id": "vqk", "question": "图片中的编号是什么？请原样回答。",
     "gold": "INVOICE-520", "text": "INVOICE-520"},
    {"id": "vql", "question": "图片中的编号是什么？请原样回答。",
     "gold": "TICKET-814", "text": "TICKET-814"},
)
_VQA_BY_ID: Dict[str, Dict[str, Any]] = {
    str(item["id"]): item for item in VQA_FIXTURES
}
_SHAPE_COLORS = {
    "red": (211, 47, 47),
    "blue": (25, 118, 210),
    "green": (56, 142, 60),
    "yellow": (251, 192, 45),
}
_VISION_COOLDOWN: Dict[str, float] = {}


def _visionProviderCooling(providerId: str) -> bool:
    import time

    return _VISION_COOLDOWN.get(str(providerId), 0.0) > time.time()


def _markVisionFailure(providerId: str) -> None:
    import time

    if str(providerId or "").strip():
        _VISION_COOLDOWN[str(providerId)] = time.time() + 120.0


def _selectVisionCandidate() -> Any:
    """经 LLMRouter 自适应选当前视觉候选，跳过冷却中的服务商。"""
    from neurova.llm.llm_router import (
        RequestType,
        get_llm_router,
        select_model_for_request,
    )

    first = select_model_for_request(RequestType.IMAGE_UNDERSTANDING)
    if first is None:
        return None
    excluded = [
        provider for provider in _VISION_COOLDOWN
        if _visionProviderCooling(provider)
    ]
    if str(first.provider_id) not in excluded:
        return first
    router = get_llm_router()
    for _ in range(5):
        selection = router.select_model(
            RequestType.IMAGE_UNDERSTANDING, exclude_providers=excluded,
        )
        if selection is None:
            return None
        if str(selection.provider_id) not in excluded:
            return selection
        excluded.append(str(selection.provider_id))
    return None


def multimodalVqaExecutorAvailable() -> bool:
    """VQA 执行器只依赖本地图像渲染与 LLMRouter，不预配视觉模型。

    视觉模型由运行时 `select_model_for_request(IMAGE_UNDERSTANDING)` 自适应
    选择；显式 env off 时仍禁用。
    """
    raw = str(os.environ.get(ENV_EXECUTOR) or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    return importlib.util.find_spec("PIL") is not None


def vqaFixtureIdFromPrompt(prompt: str) -> str:
    match = _VQA_MARKER.search(str(prompt or ""))
    if not match:
        raise ValueError("题面缺少 [vqa:<id>] 标记")
    fixtureId = match.group(1)
    if fixtureId not in _VQA_BY_ID:
        raise KeyError("未知 VQA fixture: %s" % fixtureId)
    return fixtureId


def vqaQuestionFromPrompt(prompt: str) -> str:
    return _VQA_MARKER.sub("", str(prompt or "")).strip()


def vqaPrompt(fixtureId: str) -> str:
    item = _VQA_BY_ID.get(str(fixtureId))
    if item is None:
        raise KeyError("未知 VQA fixture: %s" % fixtureId)
    return "%s [vqa:%s]" % (item["question"], fixtureId)


def vqaGold(fixtureId: str) -> str:
    item = _VQA_BY_ID.get(str(fixtureId))
    if item is None:
        raise KeyError("未知 VQA fixture: %s" % fixtureId)
    return str(item["gold"])


def renderVqaImage(fixtureId: str) -> bytes:
    """确定性绘制白底彩色形状 PNG，位置按网格分配避免重叠。"""
    from PIL import Image, ImageDraw

    item = _VQA_BY_ID.get(str(fixtureId))
    if item is None:
        raise KeyError("未知 VQA fixture: %s" % fixtureId)
    if item.get("text"):
        from neurova.benchmark.multimodal_eval import renderTextPng

        return renderTextPng(str(item["text"]))
    image = Image.new("RGB", (420, 300), "white")
    draw = ImageDraw.Draw(image)
    slots = [(70 + (index % 4) * 95, 70 + (index // 4) * 95)
             for index in range(12)]
    index = 0
    for kind, color, count in item["shapes"]:
        rgb = _SHAPE_COLORS[color]
        for _ in range(int(count)):
            x, y = slots[index]
            index += 1
            if kind == "circle":
                draw.ellipse((x - 28, y - 28, x + 28, y + 28), fill=rgb)
            elif kind == "square":
                draw.rectangle((x - 26, y - 26, x + 26, y + 26), fill=rgb)
            else:  # triangle
                draw.polygon(
                    [(x, y - 30), (x - 30, y + 26), (x + 30, y + 26)], fill=rgb
                )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def multimodalVqaTaskSpecs() -> List[Dict[str, str]]:
    return [
        {
            "taskId": str(item["id"]),
            "prompt": vqaPrompt(str(item["id"])),
            "gold": str(item["gold"]),
            "fixtureId": str(item["id"]),
            "modality": "vqa",
        }
        for item in VQA_FIXTURES
    ]


def askVisionModel(question: str, image: bytes) -> str:
    """LLMRouter 自适应选视觉模型 → MultiModelLLMClient 真调用图像问答。

    不依赖预配某个视觉模型：运行时经
    `LLMRouter.select_model_for_request(IMAGE_UNDERSTANDING)` 选当前健康候选；
    失败/空响应把服务商标记 120s 冷却并用 LLMRouter exclude 选下一候选重试
    （最多 2 次）；仍失败显式抛错（suite_eval 记 infra_answer，不伪造）。
    """
    import time

    from neurova.agent.attachment_turn_injection import visionImagePart
    from neurova.llm.multi_model_client import get_multi_model_client
    from neurova.mem_core import run_async_safely

    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": question},
            visionImagePart(image, "image/png"),
        ],
    }]

    lastError = "vision_model_unavailable"
    for attempt in range(2):
        selection = _selectVisionCandidate()
        if selection is None:
            lastError = lastError if lastError != "vision_model_unavailable" else "vision_model_unavailable"
            break
        providerId = str(getattr(selection, "provider_id", "") or "")
        modelName = str(getattr(selection, "model", "") or "")

        async def _call() -> Any:
            client = get_multi_model_client()
            return await asyncio.wait_for(
                client.chat(
                    messages,
                    model=modelName,
                    provider_id=providerId,
                    max_tokens=256,
                ),
                timeout=30,
            )

        try:
            result = run_async_safely(_call())
        except Exception as exc:  # noqa: BLE001 - 标记冷却并换下一候选
            lastError = "%s: %s" % (type(exc).__name__, exc)
            result = None
        if isinstance(result, dict) and result.get("success"):
            response = result.get("response")
            content = getattr(response, "content", None)
            if content is None and isinstance(response, dict):
                content = response.get("content") or response.get("text")
            text = str(content or "").strip()
            if text:
                return text
            lastError = "empty response"
        elif isinstance(result, dict):
            lastError = str(result.get("error") or "unknown error")
        elif result is not None:
            lastError = str(result)
        _markVisionFailure(providerId)
        if attempt == 0:
            time.sleep(0.2)
    raise RuntimeError("vision_llm_failed: %s" % lastError[:200])

def _questionWantsOcrText(question: str) -> bool:
    text = str(question or "")
    return any(marker in text for marker in (
        "读出", "读取", "编号", "文字", "写了", "内容", "原样",
    ))


class MultimodalVqaExecutor:
    """题面 → OCR 优先（文字题）→ 失败/不适用才走 LLMRouter 视觉模型。"""

    def __init__(
        self,
        ask: Optional[Callable[[str, bytes], str]] = None,
        ocr: Optional[Callable[[bytes], Any]] = None,
    ):
        self._ask = ask
        self._ocr = ocr

    def _ocrRead(self, image: bytes) -> Tuple[str, float]:
        if self._ocr is not None:
            result = self._ocr(image)
            if isinstance(result, tuple) and len(result) >= 2:
                return str(result[0] or "").strip(), float(result[1] or 0.0)
            return str(result or "").strip(), 1.0
        from neurova.benchmark.multimodal_eval import ocrImageText

        return ocrImageText(image)

    def answer(self, prompt: str) -> str:
        fixtureId = vqaFixtureIdFromPrompt(prompt)
        question = vqaQuestionFromPrompt(prompt)
        image = renderVqaImage(fixtureId)
        if _questionWantsOcrText(question) and self._ask is None and self._ocr is None:
            try:
                text, confidence = self._ocrRead(image)
            except Exception:  # noqa: BLE001 - OCR 故障转视觉兜底
                text, confidence = "", 0.0
            if text and confidence >= 0.35:
                return text
        elif _questionWantsOcrText(question):
            try:
                text, confidence = self._ocrRead(image)
            except Exception:  # noqa: BLE001
                text, confidence = "", 0.0
            if text and confidence >= 0.35:
                return text
        if self._ask is not None:
            return str(self._ask(question, image) or "")
        return askVisionModel(question, image)
