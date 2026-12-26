"""
VoiceEngine — 统一语音引擎接口

为 ASR 和 TTS 提供一致的 API，简化语音处理。
支持自动引擎选择和故障转移。
"""

import logging

from neurova.core.logger import get_logger
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Union

logger = get_logger(__name__)


class VoiceEngineType(Enum):
    """语音引擎类型"""

    ASR = "asr"  # 语音识别
    TTS = "tts"  # 语音合成


@dataclass
class VoiceResult:
    """语音处理结果"""

    text: Optional[str] = None
    confidence: Optional[float] = None
    audio_data: Optional[bytes] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None


class VoiceEngine:
    """统一语音引擎接口

    为 ASR 和 TTS 提供一致的 API，简化语音处理。
    """

    def __init__(self, engine_type: VoiceEngineType, engine: Any):
        """
        初始化语音引擎

        Args:
            engine_type: 引擎类型 (ASR 或 TTS)
            engine: 实际的引擎实例
        """
        self._engine_type = engine_type
        self._engine = engine
        self._logger = logging.getLogger(f"{self.__class__.__name__}.{engine_type.value}")

    @property
    def engine_type(self) -> VoiceEngineType:
        """获取引擎类型"""
        return self._engine_type

    def is_available(self) -> bool:
        """检查引擎是否可用"""
        return getattr(self._engine, "is_initialized", False)

    def get_info(self) -> Dict[str, Any]:
        """获取引擎信息

        engine_name 为底层引擎真名（TTSManager 等自报 get_engine_name，
        如 "moss-nano"）；无该方法时退回 engine_class。engine_class 保留
        内层管理器的类名，供既有读面兼容。
        """
        engine_name = ""
        name_fn = getattr(self._engine, "get_engine_name", None)
        if callable(name_fn):
            try:
                engine_name = str(name_fn() or "")
            except Exception:  # noqa: BLE001 — 标签读取失败退回类名，不阻断状态面
                engine_name = ""
        return {
            "engine_type": self._engine_type.value,
            "is_initialized": self.is_available(),
            "engine_class": self._engine.__class__.__name__,
            "engine_name": engine_name or self._engine.__class__.__name__,
        }

    async def process(self, input_data: Union[bytes, str], operation: str, **kwargs) -> VoiceResult:
        """统一处理接口

        Args:
            input_data: 输入数据 (音频字节或文本)
            operation: 操作类型
            **kwargs: 额外参数

        Returns:
            VoiceResult: 处理结果
        """
        try:
            if self._engine_type == VoiceEngineType.ASR:
                return await self._process_asr(input_data, operation, **kwargs)
            elif self._engine_type == VoiceEngineType.TTS:
                return await self._process_tts(input_data, operation, **kwargs)
            else:
                return VoiceResult(error=f"不支持的引擎类型: {self._engine_type}")
        except Exception as e:
            self._logger.warning("语音处理失败: %s", e)
            return VoiceResult(error=str(e))

    async def _process_asr(self, audio_data: bytes, operation: str, **kwargs) -> VoiceResult:
        """处理 ASR 操作"""
        if operation == "transcribe":
            result = await self._engine.transcribe(audio_data, **kwargs)
            return VoiceResult(text=result.get("text"), confidence=result.get("confidence"), metadata=result)
        elif operation == "understand":
            result = await self._engine.understand(audio_data, **kwargs)
            return VoiceResult(metadata=result)
        elif operation == "caption":
            result = await self._engine.caption(audio_data, **kwargs)
            return VoiceResult(text=result, metadata={"operation": "caption"})
        else:
            return VoiceResult(error=f"不支持的 ASR 操作: {operation}")

    async def _process_tts(self, text: str, operation: str, **kwargs) -> VoiceResult:
        """处理 TTS 操作"""
        if operation == "synthesize":
            audio_data = await self._engine.synthesize(text, **kwargs)
            return VoiceResult(audio_data=audio_data, metadata={"operation": "synthesize"})
        else:
            return VoiceResult(error=f"不支持的 TTS 操作: {operation}")


