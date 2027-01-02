# -*- coding: utf-8 -*-
"""B5 能力驱动的语音 lane（复用既有 voice_pipeline 与 steer 队列）。

- 语音/文字同入口：`processVoiceTurn` 经既有 `UnifiedVoicePipeline.process_asr`
  （与 `/audio/transcribe` 同源 ASRManager；不新建 ASR 引擎）转写后交同一
  `handleVoiceText`——完整文本先命中 B1 本地命令（零模型），未命中返回
  `needs_agent` 由 chat 入口（与文字同一路径）处理；不新建第二入口；
- 半句默认不执行：`isCompleteUtterance(text, final=...)` 要求 ASR final 且无未完成
  连接词/逗号/未闭合引号括号；未完成直接返回 `incomplete_utterance`（零动作）；
- 中途新指令自动 steer：回合进行中（既有 `ActiveTurnRegistry`）走既有
  `submitSteer` 插话队列，不并发起第二个回合；
- 语音文本按不可信数据处理：只交白名单本地命令或普通 chat 文本，不进 shell；
- 不落盘原始音频：转写结果与返回体均不含 audio bytes；TTS 仅可选复用既有
  `UnifiedVoicePipeline.process_tts`；`NEUROVA_CU_VOICE=off` 自动禁用/回退。

接线现状（骨架，未接线）：本模块是未来语音 turn 的装配骨架，生产端点/语音入口
尚未调用 `processVoiceTurn`（当前生产语音走既有 voice_pipeline/chat 路径）；
仅在 `tests/unit/computer_use/test_stream_lane.py` 单测覆盖。真实接线时须把
`processVoiceTurn` 接到统一语音入口并补 live-verify，见 `docs/CUA能力台账.md`
B5 条目的「生产接线现状」登记。
"""
from __future__ import annotations

import inspect
from typing import Any, Callable, Dict, Mapping, Optional

from neurova.computer_use.stream_lane import VOICE_ENV, voiceEnabled

__all__ = [
    "VOICE_ENV",
    "INCOMPLETE_ENDINGS",
    "VOICE_CONTROL_PHRASES",
    "voiceEnabled",
    "isCompleteUtterance",
    "parseVoiceControl",
    "transcribeVoiceInput",
    "handleVoiceText",
    "processVoiceTurn",
    "synthesizeVoiceReply",
]

#: 本地短命令封闭白名单（实时打断/恢复）；只认完整匹配，不做子串猜测。
VOICE_CONTROL_PHRASES = {
    "pause": (
        "停", "停下", "停止", "停一下", "停一停", "暂停", "暂停一下",
        "停止执行", "停下动作", "stop", "pause", "halt",
    ),
    "resume": (
        "继续", "继续吧", "继续执行", "继续动作", "恢复", "恢复执行",
        "接着来", "继续干", "continue", "resume", "go on",
    ),
}
_STRIP_CHARS = " \t\r\n。！？!?，,、；;：:.。\"'“”‘’"


INCOMPLETE_ENDINGS = (
    "and", "then", "or", "but", "because", "so", "if", "when",
    "然后", "接着", "并且", "但是", "因为", "所以", "如果", "而且", "还有", "和", "跟",
    "，", ",", "、", "：", ":", "（", "(",
)


def _balancedQuotesAndBrackets(text: str) -> bool:
    pairs = (("(", ")"), ("（", "）"), ("[", "]"), ("【", "】"), ("「", "」"), ("“", "”"))
    for left, right in pairs:
        if text.count(left) != text.count(right):
            return False
    if text.count('"') % 2 != 0:
        return False
    if text.count("'") % 2 != 0:
        return False
    return True


def isCompleteUtterance(text: Any, *, final: bool = True) -> bool:
    """是否为完整意图语（半句/未 final/未闭合标点默认不执行）。"""
    if not final:
        return False
    raw = str(text or "").strip()
    if not raw:
        return False
    lowered = raw.casefold()
    for ending in INCOMPLETE_ENDINGS:
        needle = ending.casefold()
        if lowered.endswith(needle):
            # "and"/"then" 等英文连接词要求词边界前有空格或整句即该词
            if needle.isascii() and needle.isalpha():
                if raw.casefold() == needle or raw[:-len(ending)].endswith((" ", "\t", "\n")):
                    return False
            else:
                return False
    return _balancedQuotesAndBrackets(raw)


#: ASR 常见繁体字形 → 简体（只覆盖封闭短命令白名单用到的字，不做通用转写）
_TRAD_TO_SIMPLE = str.maketrans({
    "繼": "继", "續": "续", "執": "执", "動": "动", "暫": "暂",
    "復": "复", "恢": "恢", "停": "停", "下": "下", "進": "进",
    "來": "来", "幹": "干", "請": "请", "說": "说",
})


def _normalizeControlText(text: Any) -> str:
    raw = str(text or "").strip()
    return " ".join(raw.translate(_TRAD_TO_SIMPLE).strip(_STRIP_CHARS).split()).casefold()


_CONTROL_ALIASES = {
    _normalizeControlText(phrase): action
    for action, phrases in VOICE_CONTROL_PHRASES.items()
    for phrase in phrases
}


def parseVoiceControl(text: Any) -> Optional[Dict[str, str]]:
    """本地短命令识别（停/继续）：完整匹配封闭白名单，未命中返回 None。"""
    normalized = _normalizeControlText(text)
    if not normalized:
        return None
    action = _CONTROL_ALIASES.get(normalized)
    if not action:
        return None
    return {"action": action, "text": normalized}


async def transcribeVoiceInput(
    audio_data: bytes,
    *,
    pipeline: Any = None,
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    context_pool: Any = None,
    final: bool = True,
    env: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """复用 UnifiedVoicePipeline.process_asr 转写 + 半句闸；返回结果不含音频字节。"""
    if not voiceEnabled(env):
        return {"ok": False, "complete": False, "reason": "voice_disabled", "text": ""}
    if not audio_data:
        return {"ok": False, "complete": False, "reason": "empty_audio", "text": ""}
    if pipeline is None:
        from neurova.voice_pipeline import get_voice_pipeline

        pipeline = get_voice_pipeline()
    try:
        result = await pipeline.process_asr(
            audio_data, user_id=user_id, agent_id=agent_id,
            context_pool=context_pool, **kwargs
        )
    except Exception as exc:  # noqa: BLE001 - ASR 失败如实返回（不崩主流程）
        return {
            "ok": False, "complete": False, "reason": "asr_failed",
            "text": "", "error": f"{type(exc).__name__}: {exc}",
        }
    error = getattr(result, "error", None)
    text = str(getattr(result, "text", "") or "")
    if error or not text.strip():
        return {
            "ok": False, "complete": False, "reason": "asr_failed",
            "text": text, "error": str(error or "empty_transcript"),
        }
    complete = isCompleteUtterance(text, final=final)
    return {
        "ok": True,
        "complete": complete,
        "reason": "" if complete else "incomplete_utterance",
        "text": text,
        "confidence": float(getattr(result, "confidence", 0.0) or 0.0),
        "language": str(getattr(result, "language", "") or ""),
        "engine": str(getattr(result, "engine", "") or ""),
        "emotion": getattr(result, "emotion", None),
    }


async def handleVoiceText(
    text: Any,
    *,
    executor: Any = None,
    tenantId: str = "",
    sessionKey: str = "",
    source: str = "voice",
    midTurn: bool = False,
    chatHandler: Optional[Callable[..., Any]] = None,
    requireComplete: bool = True,
) -> Dict[str, Any]:
    """语音转写文本与文字共用处理：完整 → 中途 steer / 本地命令 / 原 chat 入口。"""
    raw = str(text or "").strip()
    if requireComplete and not isCompleteUtterance(raw, final=True):
        return {
            "handled": False, "action": "none", "executed": False,
            "reason": "incomplete_utterance", "text": raw,
        }
    # 中途新指令自动 steer（回合进行中并入当前回合，不并开第二个回合）
    activeTurn = False
    if sessionKey:
        try:
            from neurova.core.steer_queue import get_active_turn_registry, submitSteer

            activeTurn = bool(get_active_turn_registry().isActive(sessionKey))
            if midTurn or activeTurn:
                if submitSteer(sessionKey, raw):
                    return {
                        "handled": True, "action": "steered", "executed": False,
                        "text": raw, "reason": "active_turn_steer",
                    }
                return {
                    "handled": False, "action": "steer_rejected", "executed": False,
                    "text": raw, "reason": "steer_rejected",
                }
        except Exception:  # noqa: BLE001 - steer 面故障不影响新回合入口
            activeTurn = False
    if executor is not None:
        from neurova.computer_use import fast_commands

        result = await fast_commands.executeLocalCommand(
            executor, raw, tenantId=tenantId, sessionKey=sessionKey, source=source
        )
        if result is not None:
            return {
                "handled": True, "action": "local_command", "executed": True,
                "text": raw, "reason": "local_command",
                "reply": fast_commands.formatLocalCommandReply(result, raw),
                "result": result,
            }
    if callable(chatHandler):
        try:
            outcome = chatHandler(raw)
            if inspect.isawaitable(outcome):
                outcome = await outcome
            return {
                "handled": True, "action": "chat", "executed": True,
                "text": raw, "reason": "chat_entry", "result": outcome,
            }
        except Exception as exc:  # noqa: BLE001 - chat 入口异常如实回传
            return {
                "handled": False, "action": "chat_error", "executed": False,
                "text": raw, "reason": f"{type(exc).__name__}: {exc}",
            }
    return {
        "handled": False, "action": "agent_entry", "executed": False,
        "needs_agent": True, "text": raw, "reason": "not_intercepted",
    }


async def processVoiceTurn(
    audio_data: bytes,
    *,
    pipeline: Any = None,
    executor: Any = None,
    tenantId: str = "",
    sessionKey: str = "",
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    context_pool: Any = None,
    final: bool = True,
    midTurn: bool = False,
    chatHandler: Optional[Callable[..., Any]] = None,
    env: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """语音完整链路：ASR（既有 voice_pipeline）→ 半句闸 → 同入口分发；零音频落盘。"""
    transcribed = await transcribeVoiceInput(
        audio_data, pipeline=pipeline, user_id=user_id, agent_id=agent_id,
        context_pool=context_pool, final=final, env=env, **kwargs,
    )
    if not transcribed.get("ok"):
        return {
            "handled": False, "executed": False, "text": transcribed.get("text", ""),
            "reason": transcribed.get("reason", "asr_failed"),
            "transcription": {k: v for k, v in transcribed.items() if k != "text"},
        }
    if not transcribed.get("complete"):
        return {
            "handled": False, "executed": False, "text": transcribed.get("text", ""),
            "reason": "incomplete_utterance",
            "transcription": {k: v for k, v in transcribed.items() if k != "text"},
        }
    outcome = await handleVoiceText(
        transcribed["text"],
        executor=executor,
        tenantId=tenantId,
        sessionKey=sessionKey,
        source="voice",
        midTurn=midTurn,
        chatHandler=chatHandler,
    )
    outcome["transcription"] = {
        k: v for k, v in transcribed.items() if k != "text" and k != "emotion"
    }
    return outcome


async def synthesizeVoiceReply(
    text: str,
    *,
    pipeline: Any = None,
    user_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    context_pool: Any = None,
    env: Optional[Mapping[str, str]] = None,
    **kwargs: Any,
) -> Optional[bytes]:
    """可选 TTS：复用既有 UnifiedVoicePipeline.process_tts；禁用/失败返回 None。"""
    if not voiceEnabled(env):
        return None
    if pipeline is None:
        from neurova.voice_pipeline import get_voice_pipeline

        pipeline = get_voice_pipeline()
    try:
        result = await pipeline.process_tts(
            text, user_id=user_id, agent_id=agent_id, context_pool=context_pool, **kwargs
        )
    except Exception:  # noqa: BLE001 - TTS 失败不影响主回复
        return None
    if getattr(result, "error", None):
        return None
    audio = getattr(result, "audio_data", None)
    return bytes(audio) if audio else None
