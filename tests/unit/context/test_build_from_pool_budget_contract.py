# -*- coding: utf-8 -*-
"""build_from_pool 预算契约：只留一处预算事实源（审计 2026-12-03 P2-03）。

背景：build_from_pool 曾收 ``token_budget`` 形参，但函数体只在降级分支
赋了一个局部变量后不再读取它；唯一调用方传 16000（恰等于
ContextBuilder.MAX_CONTEXT_TOKENS），线上行为暂时无差异。保留"看起来
可配、实际不生效"的参数，会让后续改预算的人静默踩空且没有报错。

本守卫钉住两件事：
1. build_from_pool 不再对外宣称每调用可配预算——预算单源是
   ContextBuilder.MAX_CONTEXT_TOKENS（与 UnifiedContextInjector 一致）；
2. 生产装配点不再传这个已退役的形参（防只删签名不删调用方）。
"""

import inspect

from neurova.context.builder import ContextBuilder


class TestBuildFromPoolBudgetContract:
    def testBuildFromPoolHasNoUnwiredBudgetKnob(self):
        params = inspect.signature(ContextBuilder.build_from_pool).parameters
        assert "token_budget" not in params, (
            "build_from_pool 不得再收 token_budget：该参数曾全程未被消费，"
            "预算单源是 ContextBuilder.MAX_CONTEXT_TOKENS（审计 2026-12-03 P2-03）"
        )

    def testAssemblyDoesNotPassRetiredBudgetArgument(self):
        from neurova.context import orchestrator_assembly

        source = inspect.getsource(orchestrator_assembly)
        assert "token_budget=" not in source, (
            "构建装配点仍在传已退役的 token_budget 实参——签名与调用方必须同批收口"
        )
