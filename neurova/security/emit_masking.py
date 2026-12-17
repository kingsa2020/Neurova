# -*- coding: utf-8 -*-
"""WS/日志出口敏感值打码（B1-a，reference_ag 加固批）——出口卫生单源。

动机：`computer_action` 事件把工具 params 全量透传给前端面板与 WS 日志，
summary 含命令前 60 字——SSH 命令行内联凭据（`sshpass -p` / `--password=`）
与 params 敏感键值（password/token/key_text/passphrase）会随事件进面板与
日志。凭据桶值本身不经 params（有独立通道），泄露通道是"命令行内联"与
"敏感键名"两类。

纪律：打码只在 **WS/日志出口** 做，不碰执行路径——模型原文参数照常执行
（脱敏不是拦截，是面板/日志面的卫生）。出口函数一律返回拷贝，不修改
调用方原 dict（原 dict 还要进幂等缓存/审计等后续消费面）。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List

#: 敏感键名（大小写不敏感；值一律替换，不看内容）
SENSITIVE_PARAM_KEYS = frozenset(
    {"password", "passwd", "token", "secret", "key_text", "passphrase",
     "api_key", "apikey", "access_token", "private_key",
     "authorization", "credential"}
)


def isSensitiveParamKey(key: str) -> bool:
    """键名是否属敏感集（唯一判定入口；privacy_gate 按同一事实源脱敏）。

    键名归一（小写、连字符转下划线）后先做精确命中，再做子串命中——
    ``db_password`` / ``x-api-key`` / ``my_access_token`` 这类复合键名仍应
    被脱敏。判定宁可多打码，不可漏出凭据值。
    """
    normalized = str(key or "").strip().lower().replace("-", "_")
    if not normalized:
        return False
    if normalized in SENSITIVE_PARAM_KEYS:
        return True
    return any(marker in normalized for marker in SENSITIVE_PARAM_KEYS if len(marker) >= 4)

_MASKED = "***"

#: 命令行内联凭据形态（高置信匹配；-p 等短参不匹配——误伤面太大）
_INLINE_PATTERNS = (
    re.compile(r"(sshpass\s+-p\s+)(\S+)"),
    re.compile(r"(--pass(?:word|phrase)\s+)(\S+)"),
    re.compile(r"(--pass(?:word|phrase)=)(\S+)"),
)


def maskSensitiveParams(params: Any) -> Dict[str, Any]:
    """params 出口拷贝打码：敏感键值替换为 ***；普通字符串值过内联形态打码
    （sshpass -p / --password= 等命令行凭据——command 键值正是这条通道）；
    嵌套 dict/list 递归。非 dict 输入返回 {}（出口健壮性）。
    """
    if not isinstance(params, dict):
        return {}
    return _maskValue(params)  # type: ignore[return-value]


def maskSensitiveText(text: str) -> str:
    """文本出口打码：命令行内联凭据形态替换为 ***；普通文本原样返回。"""
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""
    out = text
    for pat in _INLINE_PATTERNS:
        out = pat.sub(lambda m: m.group(1) + _MASKED, out)
    return out


def _maskValue(value: Any) -> Any:
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, str) and isSensitiveParamKey(k):
                out[k] = _MASKED
            else:
                out[k] = _maskValue(v)
        return out
    if isinstance(value, list):
        out2: List[Any] = [_maskValue(v) for v in value]
        return out2
    if isinstance(value, str):
        # 字符串值过内联形态打码（命令行内联凭据；无命中原样返回）
        return maskSensitiveText(value)
    return value


__all__ = [
    "SENSITIVE_PARAM_KEYS",
    "isSensitiveParamKey",
    "maskSensitiveParams",
    "maskSensitiveText",
]
