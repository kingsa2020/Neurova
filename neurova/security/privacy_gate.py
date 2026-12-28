"""E2 工具事件隐私门控。

AGENT_TOOL_RESULT 等工具事件会广播到 WS/聊天渠道预览。工具 params 里
常见 password/token/secret/api_key 等敏感键——OC 的做法是 progress 事件
必须显式 visibility:"channel"/privacy:"public" 才进 UI。Neurova 侧采取
等效的出口脱敏：载荷键（`TOOL_PAYLOAD_KEYS`）内的敏感键值脱敏 +
结果载荷键（`TOOL_RESULT_KEYS`）走内容级脱敏（结构键名与凭据形状共同覆盖，
保留非敏感纯文本） + 显式 visibility:"private" 的事件整体丢掉全部载荷键。
"""

import json
from typing import Any, Dict, List, Tuple

from neurova.core.logger import get_logger
from neurova.security.emit_masking import SENSITIVE_PARAM_KEYS, isSensitiveParamKey
from neurova.security.sensitive_info import SUMMARY_RULES, isCredentialKey, sanitizeSensitive

logger = get_logger(__name__)

#: 工具事件里承载调用参数的键名（**契约本体**，唯一事实源）。
#: 调用侧展示记录同时写 `params`（剥离展示参数后的执行参数）与 `arguments`
#: （模型原样传入的参数串，读侧重建协议消息用）——两者都是"参数载荷"，
#: 出口脱敏必须按同一契约覆盖全部载荷键；曾按单键名硬编码，新增载荷键
#: 即从 channel/SSE 出口泄露敏感值。
TOOL_PAYLOAD_KEYS: Tuple[str, ...] = ("params", "arguments")

#: 工具事件里承载执行结果的键名（**契约本体**，唯一事实源）。
#: `result` 为落盘展示记录与流式投影的结果键；`content` 为
#: 回传模型的 tool 消息/流式原生事件搭载结果的键。两者都是结果正文，
#: 出口必须走同一条内容脱敏路径；与参数载荷不同，结果允许为任意
#: 非 JSON 纯文本，不得因解析不开而整段丢弃。
TOOL_RESULT_KEYS: Tuple[str, ...] = ("result", "content")


def _redact_value(value: Any) -> str:
    s = str(value)
    if len(s) <= 4:
        return "***"
    return s[:2] + "***" + s[-2:]


def _redact_params(params: Any) -> Any:
    """递归脱敏敏感键；非 dict/list 原样返回。"""
    if isinstance(params, dict):
        out = {}
        for k, v in params.items():
            if isSensitiveParamKey(str(k)):
                out[k] = _redact_value(v)
            else:
                out[k] = _redact_params(v)
        return out
    if isinstance(params, list):
        return [_redact_params(v) for v in params]
    return params


def redactSensitiveValueByKey(key: str, value: Any) -> Any:
    """按键名判定脱敏（键驱动出口脱敏的公共入口，候选 C2）。

    trace 落盘等结构化出口按键取值时复用本判定与打码形状——键模式
    （``_SENSITIVE_KEY``）与打码形状都只有这一份定义，不另起炉灶。
    键不敏感时原样返回。"""
    if isSensitiveParamKey(str(key)):
        return _redact_value(value)
    return value


def _redact_result_value(value: Any) -> Any:
    """结果值内容级脱敏：结构键名按敏感键打码，字符串丢给单源凭据引擎。

    不改形态：dict/list 保持原容器，非字符串非容器原样返回。
    """
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isSensitiveParamKey(str(k)) or isCredentialKey(str(k)):
                out[k] = _redact_value(v)
            else:
                out[k] = _redact_result_value(v)
        return out
    if isinstance(value, list):
        return [_redact_result_value(v) for v in value]
    if isinstance(value, str):
        return sanitizeSensitive(value, SUMMARY_RULES)
    return value


def _redact_result_payload(value: Any) -> Any:
    """结果载荷脱敏：JSON 串先解析后递归，纯文本走内容凭据打码。

    不丢弃任何非空结果：解析不开的文本仍是合法结果，只对其中的
    凭据形状就地打码（与入参 JSON 丢弃语义分开）。
    """
    if isinstance(value, str):
        stripped = value.strip()
        if stripped[:1] in ("{", "["):
            try:
                parsed = json.loads(value)
            except (ValueError, TypeError):
                return sanitizeSensitive(value, SUMMARY_RULES)
            return json.dumps(_redact_result_value(parsed), ensure_ascii=False)
        return sanitizeSensitive(value, SUMMARY_RULES)
    return _redact_result_value(value)


def _redact_payload(value: Any) -> Tuple[Any, bool]:
    """按载荷自身形态脱敏；返回 (脱敏值, 是否应丢弃该键)。

    形态是契约的一部分，脱敏不改形态：dict/list 就地递归；JSON 串解析后
    仍序列化成串（`arguments` 的消费方按串取用）。解析不开则**丢弃该键**并
    出声 —— 不可定位的载荷不得原样出口（静默放行等于没脱敏）。
    """
    if isinstance(value, str):
        if not value.strip():
            return value, False
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError) as err:
            logger.warning("工具事件参数载荷不是可解析 JSON，已从出口移除: %s", err)
            return None, True
        return json.dumps(_redact_params(parsed), ensure_ascii=False), False
    return _redact_params(value), False


def redact_tool_messages_for_channel(tool_messages: List[Dict]) -> List[Dict]:
    """工具事件出口脱敏（E2）。

    规则：
    - 事件带 visibility:"private" → 丢掉全部参数与结果载荷键（事件名/状态保留，供 UI 显示）
    - 参数载荷键（`TOOL_PAYLOAD_KEYS`）中敏感键（password/token/secret/api_key…）
      的值脱敏（保留键名与形状）；解析不开的载荷整体移除
    - 结果载荷键（`TOOL_RESULT_KEYS`）走内容级脱敏：JSON 递归键名打码，
      纯文本按单源凭据规则就地打码，非敏感纯文本保留
    - 其余字段原样透传；非 dict 条目原样返回
    """
    out: List[Dict] = []
    for m in tool_messages or []:
        if not isinstance(m, dict):
            out.append(m)
            continue
        item = dict(m)
        if item.get("visibility") == "private":
            for key in TOOL_PAYLOAD_KEYS + TOOL_RESULT_KEYS:
                item.pop(key, None)
        else:
            for key in TOOL_PAYLOAD_KEYS:
                if key not in item:
                    continue
                try:
                    redacted, drop = _redact_payload(item[key])
                except Exception as e:  # noqa: BLE001 - 脱敏失败即不派发，不静默放行
                    logger.debug("%s 脱敏失败，整体移除: %s", key, e)
                    drop = True
                if drop:
                    item.pop(key, None)
                else:
                    item[key] = redacted
            for key in TOOL_RESULT_KEYS:
                if key not in item:
                    continue
                try:
                    item[key] = _redact_result_payload(item[key])
                except Exception as e:  # noqa: BLE001 - 结果脱敏失败即不派发，不静默放行
                    logger.warning("%s 结果脱敏失败，整体移除: %s", key, e)
                    item.pop(key, None)
        out.append(item)
    return out
