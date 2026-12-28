from __future__ import annotations

"""
上下文收集器 - Context Collector

负责收集、排序与无损归档上下文输入（预算裁剪只在视图层 Drawer）。
"""

from typing import List

from neurova.context.pool_models import ContextInput


class ContextCollector:
    """上下文收集器"""

    def __init__(self):
        self._contexts: List[ContextInput] = []

    def add_context(self, context: ContextInput):
        if context.tokens == 0:
            context.tokens = self._estimate_tokens(context.content)
        self._contexts.append(context)

    def collect(self) -> List[ContextInput]:
        # [归档完整性] collect() 返回全部条目且绝不截断内容：
        # 上下文池的定位是无损归档（活水），裁剪只允许发生在"视图层"（Drawer
        # 整条选取），归档本身永不被裁剪/压缩。
        return sorted(self._contexts, key=lambda x: (-x.priority, x.tokens))

    def collect_by_source(self, source) -> List[ContextInput]:
        return [ctx for ctx in self._contexts if ctx.source == source]

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        from neurova.context.token_estimator import estimate_tokens

        return estimate_tokens(text)
