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


def multimodalVqaExecutorAvailable() -> bool:
    """是否有可用的 LLM 视觉模型候选（显式 env off 时始终 False）。"""
    raw = str(os.environ.get(ENV_EXECUTOR) or "").strip().lower()
    if raw in ("0", "off", "false", "no"):
        return False
    if importlib.util.find_spec("PIL") is None:
        return False
    try:
        from neurova.llm.llm_router import RequestType, select_model_for_request

        return select_model_for_request(RequestType.IMAGE_UNDERSTANDING) is not None
    except Exception:  # noqa: BLE001 - 目录不可用按无执行器
        return False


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
    """LLMRouter 选视觉模型 → MultiModelLLMClient 真调用图像问答。

    首选模型瞬时返回空/异常时同一选择重试一次；仍失败则显式抛错
    （suite_eval 记 infra_answer，不伪造分数）。
    """
    import time

    from neurova.agent.attachment_turn_injection import visionImagePart
    from neurova.llm.llm_router import RequestType, select_model_for_request
    from neurova.llm.multi_model_client import get_multi_model_client
    from neurova.mem_core import run_async_safely

    selection = select_model_for_request(RequestType.IMAGE_UNDERSTANDING)
    if selection is None:
        raise RuntimeError("vision_model_unavailable")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": question},
            visionImagePart(image, "image/png"),
        ],
    }]

    async def _call() -> Any:
        client = get_multi_model_client()
        return await asyncio.wait_for(
            client.chat(
                messages,
                model=selection.model,
                provider_id=selection.provider_id,
                max_tokens=256,
            ),
            timeout=120,
        )

    lastError = ""
    for attempt in range(2):
        try:
            result = run_async_safely(_call())
        except Exception as exc:  # noqa: BLE001 - 视觉模型瞬时故障重试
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
        if attempt == 0:
            time.sleep(0.5)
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
