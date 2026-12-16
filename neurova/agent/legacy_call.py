"""对话管线的 legacy 直连调用组——**Agent Loop 不可用时的最后一跳**。

从 `chat_pipeline.py` 抽出的独立模块。抽出的理由不是"文件太长"，是那个文件被
`scripts/ci/perf_gate.py` 的 `hot-path-file-size` 点名成**每轮对话必经热路径**：
越过 160000B 之后，每加一条逻辑都在拖慢 review 与重构，而门禁自己写的处置就是
"新逻辑应抽到独立模块后再接线"。这一组正好是一整块能整体搬走的东西：

- `callLegacy`／`callLegacyNormal`／`callLegacyStream`：绕开 Loop 直接打 `llm_client`；
- `raiseForLlmErrorDict`：错误 dict → 分类异常（供应商错误守卫靠分类决定要不要重试）；
- `isApiConfigError`：**已退役**，取法收口到 `agent/continuation_hint`（同一件事曾有两份，
  按 AGENTS.md 教义第 6 条只留一处；本模块的调用方经 `continuation_hint` 取）。

**归属不变**：`ChatPipeline` 上仍留着同名方法作薄委托，调用点与测试面一行不用改——
搬走的是实现，不是接口（教义第 7 条：同功能先比后合，不留第二份实现各自演化）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from neurova.core.logger import get_logger

if TYPE_CHECKING:  # 只为注解：实体在 chat_pipeline，反向导入会成环
    from neurova.agent.chat_pipeline import ChatContext

logger = get_logger(__name__)


def raiseForLlmErrorText(reply: str) -> str:
    """A04-03：调用生成处的 `[LLM Error]` 文本统一归一为 LLMError 异常。

    非流式失败曾以正常回复字符串返回，主链当真实答复落会话并喂经验提炼；
    流式路径则抛异常走失败落点——同一失败三种语义。所有调用出口都经此处
    归一，交给 ChatPipeline 既有失败落点（_landFailedTurn）统一处置。
    """
    if isinstance(reply, str) and reply.startswith("[LLM Error]"):
        from neurova.llm_client import LLMError

        detail = reply[len("[LLM Error]"):].strip() or "LLM 调用失败"
        raise LLMError(detail)
    return reply


async def callLegacyNormal(pipeline, ctx: "ChatContext") -> str:
    """非流式 fallback"""
    response = await pipeline.llm_client.chat(ctx.context)
    if isinstance(response, dict):
        if response.get("success"):
            raw = response.get("response", "")
            if hasattr(raw, "content"):
                reply = raw.content
            elif isinstance(raw, dict):
                reply = raw.get("content", raw.get("text", str(raw)))
            else:
                reply = str(raw)
        else:
            from neurova.agent.loops.base import BaseAgentLoop
            from neurova.llm_client import LLMError

            rawError = response.get("error", "Unknown error")
            exc = BaseAgentLoop._raise_for_error_dict(response)
            if not isinstance(exc, LLMError):
                exc = LLMError(str(rawError))
            raise exc
    elif hasattr(response, "content"):
        reply = response.content
    else:
        reply = str(response)
    return raiseForLlmErrorText(reply)




