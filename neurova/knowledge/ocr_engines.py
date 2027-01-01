"""OCR 引擎协议与可选 provider（升级计划 A2）。

三家实现同一契约：`available()` 只回答"现在能不能用"，`recognize()` 把一张
图片字节变成（文本, 置信度, 引擎名）。选择单源在 `selectOcrEngine`：
`NEUROVA_KB_OCR_ENGINE=rapidocr|paddle|tesseract|auto`，缺省 rapidocr——
历史行为逐字不变。`auto` 按此顺序取第一个可用的，全不可用时返回首选实例，
由调用点对用户显式 `ocr_unavailable`，不静默换引擎。

全都不下载模型：依赖不在这个进程里就是不可用，如实报 `ocr_unavailable`，
不 pip install、不拉模型文件。OCR 结果只有"文本+置信度"这一种形状，
下游（document_pipeline 的 ocrMeta、覆盖率/置信度读数）不感知 provider 差异。
"""
from __future__ import annotations

import io
import os
import shutil
import threading
from typing import Any, List, Optional, Protocol, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

OCR_ENGINE_ENV = "NEUROVA_KB_OCR_ENGINE"

#: 引擎实例单例缓存（AS-E1）：kind → engine 实例；RLock 防并发首建竞态。
#: 每次调用都 new 实例会让 RapidOcrEngine._engine（实例字段）恒为 None，
#: 于是每次 recognize 都重新 RapidOCR() 加载模型（实测 ~500ms/次）。
_ENGINE_INSTANCES: dict = {}
_ENGINE_INSTANCES_LOCK = threading.RLock()
#: 模型加载锁：单例内并发首个 recognize 只加载一次（避免双份 ONNX 模型）。
_ENGINE_MODEL_LOAD_LOCK = threading.RLock()


class DocumentParseError(Exception):
    """与 document_pipeline 同形的解析错误（reason, message）。

    独立定义会造成两个异常类并行；这里从原模块取——只在 recognize 失败路径
    惰性 import，避免 ocr_engines ← document_pipeline 的反向依赖。
    """

    @staticmethod
    def _error(reason: str, message: str) -> Exception:
        from neurova.knowledge.document_pipeline import DocumentParseError as Err

        return Err(reason, message)


class OcrEngine(Protocol):
    """OCR 引擎契约：available/recognize；recognize_blocks 供屏幕坐标定位复用。"""

    name: str

    def available(self) -> bool:
        ...

    def recognize(self, image: bytes) -> Tuple[str, float, str]:
        ...

    def recognize_blocks(self, image: bytes) -> List[dict]:
        ...


def _imageToRgbArray(image: bytes) -> Any:
    import numpy as np
    from PIL import Image

    return np.array(Image.open(io.BytesIO(image)).convert("RGB"))


def _assembleLines(items: List[Tuple[str, float]]) -> Tuple[str, float, ...]:
    lines = [text for text, _score in items if text]
    scores = [float(score) for _text, score in items if score is not None]
    confidence = sum(scores) / len(scores) if scores else 0.0
    return "\n".join(lines), round(confidence, 4)


def _boxToBbox(box: Any) -> Optional[List[int]]:
    """OCR 框（4 点或 8 数）→ [x, y, width, height]；非法返回 None。"""
    points: List[Tuple[float, float]] = []
    try:
        if isinstance(box, (list, tuple)) and len(box) == 4 and all(
            isinstance(point, (list, tuple)) and len(point) >= 2 for point in box
        ):
            points = [(float(point[0]), float(point[1])) for point in box]
        elif isinstance(box, (list, tuple)) and len(box) >= 8:
            numbers = [float(value) for value in box[:8]]
            points = [(numbers[i], numbers[i + 1]) for i in range(0, 8, 2)]
    except (TypeError, ValueError, IndexError):
        return None
    if not points:
        return None
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    left, top = int(min(xs)), int(min(ys))
    right, bottom = int(max(xs)), int(max(ys))
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    return [max(left, 0), max(top, 0), width, height]


def _makeBlock(text: Any, score: Any, box: Any) -> Optional[dict]:
    value = str(text or "").strip()
    bbox = _boxToBbox(box)
    if not value or bbox is None:
        return None
    try:
        confidence = round(float(score), 4)
    except (TypeError, ValueError):
        confidence = 0.0
    return {"text": value, "bbox": bbox, "confidence": confidence}


class RapidOcrEngine:
    """RapidOCR 的惰性封装；未安装时 available()=False，不抛到调用方。"""

    name = "rapidocr"
    _engine: Any = None

    def available(self) -> bool:
        return self._load() is not None

    def _load(self) -> Any:
        with _ENGINE_MODEL_LOAD_LOCK:
            if self._engine is not None:
                return self._engine
            try:
                from rapidocr_onnxruntime import RapidOCR  # type: ignore

                self._engine = RapidOCR()
                return self._engine
            except Exception:  # noqa: BLE001 - 新包名/旧包名都试
                try:
                    from rapidocr import RapidOCR  # type: ignore

                    self._engine = RapidOCR()
                    return self._engine
                except Exception as exc:  # noqa: BLE001
                    logger.debug("RapidOCR 不可用: %s", exc)
                    return None

    def _rows(self, image: bytes) -> List[Any]:
        engine = self._load()
        if engine is None:
            raise DocumentParseError._error("ocr_unavailable", "RapidOCR 未安装或不可用")
        try:
            array = _imageToRgbArray(image)
            result, _elapse = engine(array)
        except Exception as exc:  # noqa: BLE001
            raise DocumentParseError._error("ocr_failed", str(exc)) from exc
        return list(result or [])

    def recognize(self, image: bytes) -> Tuple[str, float, str]:
        items: List[Tuple[str, float]] = []
        for row in self._rows(image):
            try:
                _box, text, score = row[0], row[1], row[2]
            except (IndexError, TypeError):
                continue
            items.append((str(text), float(score)))
        text, confidence = _assembleLines(items)
        return text, confidence, self.name

    def recognize_blocks(self, image: bytes) -> List[dict]:
        blocks: List[dict] = []
        for row in self._rows(image):
            try:
                box, text, score = row[0], row[1], row[2]
            except (IndexError, TypeError):
                continue
            block = _makeBlock(text, score, box)
            if block:
                blocks.append(block)
        return blocks


class PaddleOcrEngine:
    """PaddleOCR 的惰性封装；契约与 RapidOCR 完全同形（升级计划 A2）。"""

    name = "paddle"
    _engine: Any = None

    def available(self) -> bool:
        return self._load() is not None

    def _load(self) -> Any:
        with _ENGINE_MODEL_LOAD_LOCK:
            if self._engine is not None:
                return self._engine
            try:
                from paddleocr import PaddleOCR  # type: ignore

                self._engine = PaddleOCR(use_angle_cls=True, lang="ch", show_log=False)
                return self._engine
            except Exception as exc:  # noqa: BLE001
                logger.debug("PaddleOCR 不可用: %s", exc)
                return None

    def _page(self, image: bytes) -> List[Any]:
        engine = self._load()
        if engine is None:
            raise DocumentParseError._error("ocr_unavailable", "PaddleOCR 未安装或不可用")
        try:
            array = _imageToRgbArray(image)
            result = engine.ocr(array, cls=True)
        except Exception as exc:  # noqa: BLE001
            raise DocumentParseError._error("ocr_failed", str(exc)) from exc
        # paddleocr 新旧版本返回形状不同：[[box,(text,score)],...] 或
        # [[[box,(text,score)],...]]。取第一个非空的页级列表，不认第二套形状名。
        page = result[0] if result and isinstance(result[0], list) and result[0] \
            and isinstance(result[0][0], list) else result
        return list(page or [])

    def recognize(self, image: bytes) -> Tuple[str, float, str]:
        items: List[Tuple[str, float]] = []
        for row in self._page(image):
            try:
                _box, (text, score) = row[0], row[1]
            except (IndexError, TypeError, ValueError):
                continue
            items.append((str(text), float(score)))
        text, confidence = _assembleLines(items)
        return text, confidence, self.name

    def recognize_blocks(self, image: bytes) -> List[dict]:
        blocks: List[dict] = []
        for row in self._page(image):
            try:
                box, (text, score) = row[0], row[1]
            except (IndexError, TypeError, ValueError):
                continue
            block = _makeBlock(text, score, box)
            if block:
                blocks.append(block)
        return blocks


class TesseractOcrEngine:
    """Tesseract 的惰性封装；pytesseract 与二进制都不可用即如实报缺。"""

    name = "tesseract"

    def available(self) -> bool:
        try:
            import pytesseract  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            logger.debug("Tesseract 不可用（缺 pytesseract）: %s", exc)
            return False
        if not shutil.which("tesseract"):
            logger.debug("Tesseract 不可用（缺 tesseract 可执行文件）")
            return False
        return True

    def recognize(self, image: bytes) -> Tuple[str, float, str]:
        if not self.available():
            raise DocumentParseError._error(
                "ocr_unavailable", "Tesseract 未安装或不可用")
        try:
            from PIL import Image

            import pytesseract

            img = Image.open(io.BytesIO(image)).convert("RGB")
            text = pytesseract.image_to_string(img)
            data = pytesseract.image_to_data(
                img, output_type=pytesseract.Output.DICT)
            confs = [float(c) / 100.0 for c in data.get("conf", [])
                     if str(c) not in ("-1", "-1.0") and str(c) != ""]
        except Exception as exc:  # noqa: BLE001
            raise DocumentParseError._error("ocr_failed", str(exc)) from exc
        confidence = sum(confs) / len(confs) if confs else 0.0
        return text.strip(), round(confidence, 4), self.name

    def recognize_blocks(self, image: bytes) -> List[dict]:
        if not self.available():
            raise DocumentParseError._error(
                "ocr_unavailable", "Tesseract 未安装或不可用")
        try:
            from PIL import Image

            import pytesseract

            img = Image.open(io.BytesIO(image)).convert("RGB")
            data = pytesseract.image_to_data(
                img, output_type=pytesseract.Output.DICT)
        except Exception as exc:  # noqa: BLE001
            raise DocumentParseError._error("ocr_failed", str(exc)) from exc
        lines: dict = {}
        for index, word in enumerate(data.get("text", [])):
            value = str(word or "").strip()
            if not value:
                continue
            try:
                confidence = float(data["conf"][index])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if confidence < 0:
                continue
            key = (
                int(data.get("block_num", [0])[index]),
                int(data.get("par_num", [0])[index]),
                int(data.get("line_num", [0])[index]),
            )
            entry = lines.setdefault(key, {"words": [], "scores": [], "bbox": None})
            entry["words"].append(value)
            entry["scores"].append(confidence / 100.0)
            try:
                left = int(data["left"][index])
                top = int(data["top"][index])
                width = int(data["width"][index])
                height = int(data["height"][index])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if entry["bbox"] is None:
                entry["bbox"] = [left, top, left + width, top + height]
            else:
                bbox = entry["bbox"]
                bbox[0] = min(bbox[0], left)
                bbox[1] = min(bbox[1], top)
                bbox[2] = max(bbox[2], left + width)
                bbox[3] = max(bbox[3], top + height)
        blocks: List[dict] = []
        for entry in lines.values():
            bbox = entry.get("bbox")
            if not bbox:
                continue
            width = bbox[2] - bbox[0]
            height = bbox[3] - bbox[1]
            if width <= 0 or height <= 0:
                continue
            scores = entry.get("scores") or [0.0]
            blocks.append({
                "text": " ".join(entry["words"]),
                "bbox": [max(bbox[0], 0), max(bbox[1], 0), width, height],
                "confidence": round(sum(scores) / len(scores), 4),
            })
        return blocks


_ENGINE_CLASSES = {
    "rapidocr": RapidOcrEngine,
    "paddle": PaddleOcrEngine,
    "tesseract": TesseractOcrEngine,
}
_AUTO_ORDER = ("rapidocr", "paddle", "tesseract")


def _engineFor(kind: str) -> OcrEngine:
    """按 kind 取单例引擎（R6：选择器是唯一出口；测试可经 reset 清缓存）。"""
    with _ENGINE_INSTANCES_LOCK:
        engine = _ENGINE_INSTANCES.get(kind)
        if engine is None:
            engine = _ENGINE_CLASSES[kind]()
            _ENGINE_INSTANCES[kind] = engine
        return engine


def _resetEngineCacheForTest() -> None:
    """测试清理单例缓存（生产路径不调用）。"""
    with _ENGINE_INSTANCES_LOCK:
        _ENGINE_INSTANCES.clear()


def selectOcrEngine(requested: Optional[str] = None) -> OcrEngine:
    """引擎选择单源：缺省 rapidocr（历史行为逐字不变）。

    未知引擎名抛 ValueError——配置错在配置处暴露，回落会让写错的环境变量静默。
    同 kind 返回同一实例（AS-E1），避免每次 recognize 重建模型。
    """
    name = str(requested or os.environ.get(OCR_ENGINE_ENV) or "rapidocr").strip().lower()
    if name == "auto":
        for kind in _AUTO_ORDER:
            engine = _engineFor(kind)
            if engine.available():
                return engine
        # 全不可用：返回首选实例，调用点对其 available()/recognize() 显式
        # ocr_unavailable——"都没装"必须是可读的失败，不是静默降级。
        return _engineFor("rapidocr")
    if name not in _ENGINE_CLASSES:
        raise ValueError(
            "未知 OCR 引擎 %r（NEUROVA_KB_OCR_ENGINE 可选：%s；auto 按序取第一个可用）"
            % (name, "/".join(_ENGINE_CLASSES)))
    return _engineFor(name)
