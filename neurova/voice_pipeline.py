"""
UnifiedVoicePipeline — 统一语音处理管线

解决语音系统碎片化问题：
1. ASR → 上下文 → 记忆 的统一入口
2. TTS → 上下文 → 记忆 的统一入口
3. 语音情感自动注入上下文
4. VoiceMemoryBridge 与上下文系统深度集成

设计原则：
- 深模块：小接口 (process_asr, process_tts)，深实现（自动编排 ASR/TTS/Context/Memory/Emotion）
- 单一入口：Agent 只需调用 pipeline.process_asr()，自动完成所有后续处理
- 接缝设计：在语音处理与上下文/记忆之间创建清晰接缝
"""

from neurova.core.logger import get_logger
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from neurova.core.lazy_singleton import lazySingleton

logger = get_logger(__name__)

#: 初始化失败后的重试退避（秒）：E-30——失败不得锁死为已初始化，也不做热循环重试。
INIT_RETRY_BACKOFF_SECONDS = 5.0


def _resolveAppStateManagers():
    """读取 API 进程已装配的 ASR/TTS 管理器（E-11）。

    返回 (asr_manager, tts_manager, app_state_present)。仅在 app 模块已加载时
    读取——不在语音管线里反向 import 整个 API 应用；独立运行（CLI/单测）时
    app_state_present=False，才允许本地回退构造。
    """
    import sys

    app_mod = sys.modules.get("neurova.api.app")
    if app_mod is None:
        return None, None, False
    getter = getattr(app_mod, "get_app_state", None)
    state = getter() if callable(getter) else None
    if state is None:
        return None, None, False
    return getattr(state, "asr_manager", None), getattr(state, "tts_manager", None), True


@dataclass
class VoicePipelineResult:
    """语音管线处理结果"""

    # ASR 结果
    text: str = ""
    confidence: float = 0.0
    language: str = "zh"
    engine: str = "unknown"
    duration_ms: int = 0

    # 情感分析结果
    emotion: Optional[Dict[str, Any]] = None

    # TTS 结果
    audio_data: Optional[bytes] = None
    tts_engine: str = "unknown"
    tts_voice: str = "default"
    tts_duration_ms: int = 0

    # 上下文注入状态
    context_injected: bool = False

    # 记忆记录状态
    memory_recorded: bool = False

    # 元数据
    metadata: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    @property
    def success(self) -> bool:
        return self.error is None and (self.text or self.audio_data)


class UnifiedVoicePipeline:
    """统一语音处理管线

    统一 ASR → 上下文 → 记忆 的处理流程：
    - process_asr(): ASR 处理 + 情感分析 + 上下文注入 + 记忆记录
    - process_tts(): TTS 处理 + 上下文注入 + 使用记录
    - process_voice_interaction(): 完整语音交互（ASR + LLM + TTS）

    依赖：
    - VoiceContextModule: 语音上下文集成
    - VoiceMemoryBridge: 语音记忆桥接
    - ASRManager: ASR 引擎管理
    - TTSManager: TTS 引擎管理
    """

    def __init__(self):
        self._voice_context_module = None
        self._voice_memory_bridge = None
        self._asr_manager = None
        self._tts_manager = None
        self._initialized = False
        self._init_retry_after = 0.0
        self._init_retry_backoff = INIT_RETRY_BACKOFF_SECONDS

    def _ensure_initialized(self):
        """延迟初始化依赖模块

        fail-soft 保持（单件失败不阻断主流程），但失能必须留 WARNING 级线索
        （审计 3.2-15：原 debug 级让"语音链路静默失能"零线索，事后归因全靠猜）。

        E-11：API 进程已有 app_state 装配的 asr_manager/tts_manager 时直接复用，
        不再自建第二份（避免绕过配置/重复加载模型）。
        E-30：任一装配失败不置 `_initialized=True`；留退避窗口，下次调用重试缺失项。
        """
        if self._initialized:
            return
        import time as _time

        now = _time.monotonic()
        if now < self._init_retry_after:
            return

        disabled: list = []

        if self._voice_context_module is None:
            try:
                from neurova.voice_context_module import get_voice_context_module

                self._voice_context_module = get_voice_context_module()
            except Exception as e:
                disabled.append("VoiceContextModule")
                logger.warning("VoiceContextModule 装配失败（语音上下文注入失能）: %s", e)

        # VoiceMemoryBridge 不在此处构造：它的 memory_manager/emotion/evolution 依赖
        # 属于各个 Agent（隔离边界），由调用方按请求注入（process_asr/process_tts 的
        # voice_memory_bridge 参数）。自建无依赖桥只会返回 success 却什么都不落库。

        app_asr, app_tts, app_present = _resolveAppStateManagers()
        if self._asr_manager is None:
            if app_asr is not None:
                self._asr_manager = app_asr
            elif app_present:
                # app_state 已存在但 ASR 未装配（配置关闭/启动失败）：尊重其决定，不重复建
                pass
            else:
                try:
                    from neurova.asr.manager import ASRManager

                    self._asr_manager = ASRManager()
                except Exception as e:
                    disabled.append("ASRManager")
                    logger.warning("ASRManager 装配失败（语音识别失能）: %s", e)

        if self._tts_manager is None:
            if app_tts is not None:
                self._tts_manager = app_tts
            elif app_present:
                pass
            else:
                try:
                    from neurova.tts.manager import TTSManager

                    self._tts_manager = TTSManager()
                except Exception as e:
                    disabled.append("TTSManager")
                    logger.warning("TTSManager 装配失败（语音合成失能）: %s", e)

        if disabled:
            logger.warning("语音链路部分失能: %s——相关语音端点将不可用或退化为直通", ", ".join(disabled))
            self._init_retry_after = now + float(self._init_retry_backoff)
            self._initialized = False
            return

        self._initialized = True

    async def process_asr(
        self,
        audio_data: bytes,
        user_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        context_pool: Optional[Any] = None,
        voice_memory_bridge: Optional[Any] = None,
        **kwargs,
    ) -> VoicePipelineResult:
        """处理 ASR：识别 + 情感分析 + 上下文注入 + 记忆记录

        Args:
            audio_data: 音频数据
            user_id: 用户 ID
            agent_id: Agent ID
            context_pool: ContextPool 实例（可选，自动注入）
            voice_memory_bridge: 调用方所属 Agent 的 VoiceMemoryBridge 实例
                （带 memory_manager/emotion/evolution 依赖；无则本步不写记忆）
            **kwargs: 传递给 ASR 的额外参数

        Returns:
            VoicePipelineResult
        """
        self._ensure_initialized()
        result = VoicePipelineResult()

        # 1. ASR 识别
        measuredConfidence = None
        try:
            if self._asr_manager:
                asr_result = await self._asr_manager.transcribe(audio_data, **kwargs)
                result.text = asr_result.get("text", "")
                rawConfidence = asr_result.get("confidence")
                if rawConfidence is not None:
                    try:
                        measuredConfidence = float(rawConfidence)
                    except (TypeError, ValueError):
                        measuredConfidence = None
                result.confidence = measuredConfidence if measuredConfidence is not None else 0.0
                result.language = asr_result.get("language", "zh")
                result.engine = str(
                    asr_result.get("engine")
                    or getattr(self._asr_manager, "engine_name", None)
                    or "unknown"
                )
                durationMs = asr_result.get("duration_ms")
                if durationMs is None and asr_result.get("duration_sec") is not None:
                    try:
                        durationMs = int(round(float(asr_result["duration_sec"]) * 1000))
                    except (TypeError, ValueError):
                        durationMs = 0
                result.duration_ms = int(durationMs or 0)
            else:
                result.error = "ASRManager 不可用"
                return result
        except Exception as e:
            result.error = f"ASR 识别失败: {e}"
            logger.warning(result.error)
            return result

        if not result.text:
            result.error = "ASR 识别结果为空"
            return result

        # 2. 情感分析
        result.emotion = self._analyze_emotion(result.text)

        # 3. 构建语音上下文并注入
        asr_dict = {
            "text": result.text,
            "language": result.language,
            "engine": result.engine,
            "duration_ms": result.duration_ms,
        }
        # 置信度只在引擎真的给出时入字典：不凭空造 0.0 让下游把它当"低于阈值"
        if measuredConfidence is not None:
            asr_dict["confidence"] = measuredConfidence

        if self._voice_context_module and context_pool:
            try:
                voice_context = self._voice_context_module.build_voice_context(
                    asr_result=asr_dict,
                )
                # 注入情感
                if result.emotion:
                    voice_context["emotion"] = result.emotion

                from neurova.core.turn_context import get_turn_chat_scope, get_turn_session_id

                self._voice_context_module.inject_metadata(
                    context_pool,
                    voice_context,
                    session_id=get_turn_session_id(),
                    scope=get_turn_chat_scope(),
                )
                result.context_injected = True
                logger.debug("语音上下文已注入 ContextPool")
            except Exception as e:
                logger.warning("语音上下文注入失败: %s", e)

        # 4. 记录到语音记忆（桥接实例由调用方注入；不再使用管线自建的无依赖桥）
        memory_bridge = voice_memory_bridge if voice_memory_bridge is not None else self._voice_memory_bridge
        if memory_bridge and user_id and agent_id:
            try:
                memory_result = await memory_bridge.record_asr_result(
                    asr_result=asr_dict,
                    user_id=user_id,
                    agent_id=agent_id,
                )
                result.memory_recorded = memory_result.success
                logger.debug("ASR 结果已记录到语音记忆")
            except Exception as e:
                logger.warning("语音记忆记录失败: %s", e)

        result.metadata = {
            "asr_dict": asr_dict,
            "emotion": result.emotion,
        }

        return result

    async def process_tts(
        self,
        text: str,
        user_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        context_pool: Optional[Any] = None,
        voice: Optional[str] = None,
        voice_memory_bridge: Optional[Any] = None,
        **kwargs,
    ) -> VoicePipelineResult:
        """处理 TTS：合成 + 上下文注入 + 使用记录

        Args:
            text: 要合成的文本
            user_id: 用户 ID
            agent_id: Agent ID
            context_pool: ContextPool 实例（可选，自动注入）
            voice: TTS 音色
            voice_memory_bridge: 调用方所属 Agent 的 VoiceMemoryBridge 实例
                （带 memory_manager/emotion/evolution 依赖；无则本步不写记忆）
            **kwargs: 传递给 TTS 的额外参数

        Returns:
            VoicePipelineResult
        """
        self._ensure_initialized()
        result = VoicePipelineResult()
        result.text = text

        # 1. TTS 合成
        start_time = datetime.now(timezone.utc)
        try:
            if self._tts_manager:
                tts_kwargs = dict(kwargs)
                if voice:
                    tts_kwargs["voice"] = voice

                audio_data = await self._tts_manager.synthesize(text, **tts_kwargs)
                result.audio_data = audio_data

                elapsed_ms = int((datetime.now(timezone.utc) - start_time).total_seconds() * 1000)
                result.tts_duration_ms = elapsed_ms
                _getName = getattr(self._tts_manager, "get_engine_name", None)
                if callable(_getName):
                    result.tts_engine = str(_getName() or "unknown")
                else:
                    result.tts_engine = str(
                        getattr(self._tts_manager, "_engine_name", None)
                        or getattr(self._tts_manager, "_active_engine_name", None)
                        or "unknown"
                    )
                result.tts_voice = voice or "default"
            else:
                result.error = "TTSManager 不可用"
                return result
        except Exception as e:
            result.error = f"TTS 合成失败: {e}"
            logger.warning(result.error)
            return result

        # 2. 构建语音上下文并注入
        tts_dict = {
            "engine": result.tts_engine,
            "voice": result.tts_voice,
            "duration_ms": result.tts_duration_ms,
            "audio_size_bytes": len(result.audio_data) if result.audio_data else 0,
            "text_length": len(text or ""),
            "success": result.error is None and bool(result.audio_data),
            "error": result.error,
        }

        if self._voice_context_module and context_pool:
            try:
                voice_context = self._voice_context_module.build_voice_context(
                    tts_result=tts_dict,
                )
                from neurova.core.turn_context import get_turn_chat_scope, get_turn_session_id

                self._voice_context_module.inject_metadata(
                    context_pool,
                    voice_context,
                    session_id=get_turn_session_id(),
                    scope=get_turn_chat_scope(),
                )
                result.context_injected = True
                logger.debug("TTS 上下文已注入 ContextPool")
            except Exception as e:
                logger.warning("TTS 上下文注入失败: %s", e)

        # 3. 记录 TTS 使用（桥接实例由调用方注入；不再使用管线自建的无依赖桥）
        memory_bridge = voice_memory_bridge if voice_memory_bridge is not None else self._voice_memory_bridge
        if memory_bridge and user_id and agent_id:
            try:
                memory_result = await memory_bridge.record_tts_usage(
                    tts_result=tts_dict,
                    user_id=user_id,
                    agent_id=agent_id,
                )
                result.memory_recorded = memory_result.success
                logger.debug("TTS 使用已记录到语音记忆")
            except Exception as e:
                logger.warning("TTS 使用记录失败: %s", e)

        result.metadata = {
            "tts_dict": tts_dict,
        }

        return result

    def _analyze_emotion(self, text: str) -> Optional[Dict[str, Any]]:
        """分析文本情感"""
        if not self._voice_context_module:
            return None
        try:
            return self._voice_context_module.analyze_emotion(text)
        except Exception as e:
            logger.debug("情感分析失败: %s", e)
            return None

    def get_pipeline_stats(self) -> Dict[str, Any]:
        """获取管线状态统计"""
        self._ensure_initialized()
        return {
            "voice_context_module": self._voice_context_module is not None,
            "voice_memory_bridge": self._voice_memory_bridge is not None,
            "asr_manager": self._asr_manager is not None,
            "tts_manager": self._tts_manager is not None,
        }


# 单例管理
_pipeline_instance: Optional[UnifiedVoicePipeline] = None


@lazySingleton("_pipeline_instance")
def get_voice_pipeline() -> UnifiedVoicePipeline:
    """获取 UnifiedVoicePipeline 单例"""
    return UnifiedVoicePipeline()


def reset_voice_pipeline():
    """重置 UnifiedVoicePipeline 单例"""
    global _pipeline_instance
    _pipeline_instance = None
