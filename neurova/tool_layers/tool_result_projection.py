"""工具结果有界投影与失败判据。"""
import json

__all__ = [
    "TOOL_RESULT_PROJECTION_CHARS", "_TOOL_PROJECTION_EDGE_SHARE",
    "TOOL_SPAN_ERROR_CHARS", "toolResultLooksFailed", "projectToolResult",
]


TOOL_RESULT_PROJECTION_CHARS = 2000


_TOOL_PROJECTION_EDGE_SHARE = 0.4


TOOL_SPAN_ERROR_CHARS = 300


def toolResultLooksFailed(content: str) -> bool:
    """判断工具结果正文是否为失败形态（"失败结果不折叠"纪律的判据单源）。

    结构化 JSON 按 success=False / 非空 error 判；非结构化原文保守视为
    非失败（不因判据缺失而额外折叠诊断信息）。
    """
    try:
        data = json.loads(str(content or ""))
    except (TypeError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    if data.get("success") is False:
        return True
    return bool(data.get("error"))


def projectToolResult(
    content: str,
    *,
    success: bool,
    tool_name: str = "",
    call_id: str = "",
) -> str:
    """工具结果有界投影：超上限的成功结果换成 头+显式省略+尾 的投影。

    - 失败结果**一律不折叠**（诊断正文是模型自我纠正的依据，既有纪律）；
    - 句柄（tool/call_id）随投影携带，指向可取回的原文（recall_history 直取）；
    - 上限 TOOL_RESULT_PROJECTION_CHARS 具名，头尾份额具名——无字面量尺度。
    """
    text = str(content or "")
    if not success:
        return text
    if len(text) <= TOOL_RESULT_PROJECTION_CHARS:
        return text
    edge = max(1, int(TOOL_RESULT_PROJECTION_CHARS * _TOOL_PROJECTION_EDGE_SHARE))
    omitted = len(text) - edge * 2
    pointer = (
        f"[工具结果有界投影: tool={tool_name or 'tool'} call={call_id or '未知'} "
        f"原始 {len(text)} 字符，中段省略 {omitted} 字符；"
        f'完整原文经 recall_history(session_id, tool_call_id="{call_id or ""}") 取回]'
    )
    projected = f"{text[:edge]}\n{pointer}\n{text[-edge:]}"
    if len(projected) > TOOL_RESULT_PROJECTION_CHARS:
        # 防御性钳制（头尾份额理论内不超限；尺度仍走具名常量）
        projected = projected[:TOOL_RESULT_PROJECTION_CHARS]
    return projected
