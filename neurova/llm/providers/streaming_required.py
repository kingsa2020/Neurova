"""流式专用网关拒绝文案的单源识别。

OpenAI 兼容网关强制 ``stream=true`` 时，对非流式请求的报错措辞并不统一。
聊天客户端与连接探测共用这一判据，避免两处词表漂移把可用模型误判为不可用。
"""

from __future__ import annotations

STREAMING_REQUIRED_MARKERS = (
    "streaming is required",
    "stream is required",
    "set 'stream': true",
    'set "stream": true',
)


def isStreamingRequiredError(error: object) -> bool:
    """按统一标记判断错误是否要求流式响应。"""
    message = str(error or "").lower()
    return any(marker in message for marker in STREAMING_REQUIRED_MARKERS)
