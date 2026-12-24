# -*- coding: utf-8 -*-
"""原生协议客户端请求体组装公共混入（Anthropic / Gemini 共用）。

把「工具键声明位过滤 → 系统消息归一 → 最大输出解析 → 原生联网搜索注入 →
推理参数应用」这段原本在 anthropic_client / gemini_client 各抄一份的 `_body`
收口为一处（AGENTS.md 修复教义第 7 条）；协议差异由子类的
`_buildProviderBody` / `_injectNativeSearch` 提供。
"""

from __future__ import annotations


class NativeBodyMixin:
    """原生协议请求体组装（Anthropic / Gemini 共同前置与后置）。"""

    def _body(self, messages, **kwargs) -> dict:
        """组装请求体：共享段走本混入，协议差异走子类两个钩子。

        工具键先过声明位（`compat.supports_tools` / `supports_tool_choice`）：
        未声明的网关一律剔除并留一行点名 `not_supported` 的日志。
        """
        compat = getattr(self.config, "compat", None)
        if compat is not None:
            from neurova.llm.provider_compat import dropUnsupportedToolKeys

            dropUnsupportedToolKeys(compat, kwargs, self.logger, where=f"{self.provider_id}._body")
        from neurova.llm.model_limits import resolve_request_max_tokens
        from neurova.llm.model_metadata import (
            applyReasoningParamsToRequest,
            modelFlag,
            normalizeSystemMessagesForModel,
        )

        messages = normalizeSystemMessagesForModel(
            messages, self.provider_id, self.config.model
        )
        maxTokens = resolve_request_max_tokens(
            self.config.model,
            self.provider_id,
            kwargs.get("max_tokens", self.config.max_tokens),
        )
        body = self._buildProviderBody(messages, maxTokens, kwargs)
        if modelFlag(self.provider_id, self.config.model, "native_web_search", default=False):
            self._injectNativeSearch(body)
        applyReasoningParamsToRequest(
            body, self.provider_id, self.config.model, kwargs.get("thinking_effort")
        )
        return body
