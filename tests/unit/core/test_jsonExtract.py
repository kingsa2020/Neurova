# -*- coding: utf-8 -*-
"""LLM JSON 提取单源契约（审计 §5 JSON 提取 ×2 组收口）。"""

from neurova.core.json_extract import extractJsonObject


class TestExtractJsonObject:
    def test_fenced_json(self):
        assert extractJsonObject('x\n```json\n{"a": 1}\n```\ny') == {"a": 1}

    def test_bare_object_with_prose(self):
        assert extractJsonObject('前缀 {"a": {"b": 2}} 后缀') == {"a": {"b": 2}}

    def test_multiple_fences_prefers_first_valid(self):
        text = '```json\n{"a": 1}\n```\n说明\n```json\n{"b": 2}\n```'
        assert extractJsonObject(text) == {"a": 1}

    def test_non_json_or_empty_is_none(self):
        assert extractJsonObject("no json") is None
        assert extractJsonObject("") is None
        assert extractJsonObject("[1, 2]") is None


def test_llmParsersShareSingleExtractor():
    import neurova.agent.goal_verifier as gv
    import neurova.agent.review as rv
    import neurova.knowledge.graph_bridge as gb
    import neurova.knowledge.ontology.schema_suggester as ss

    assert not hasattr(gv, "_extractJsonBlock"), "goal_verifier 仍带重复提取实现"
    assert not hasattr(rv, "_extract_json_block"), "review 仍带重复提取实现"
    assert not hasattr(gb, "_parse_llm_json"), "graph_bridge 仍带重复提取实现"
    assert not hasattr(gb, "_FENCE_RE"), "graph_bridge 仍带重复围栏正则"
    assert not hasattr(ss, "_FENCE_RE"), "schema_suggester 仍带重复围栏正则"
    assert ss.parseLlmJson is extractJsonObject, "parseLlmJson 应为单源别名"


def test_goalVerdictAndReviewUseSharedFencePreference():
    from neurova.agent.goal_verifier import parseGoalVerdict
    from neurova.agent.review import parse_review_output

    gvText = '```json\n{"achieved": true, "confidence": 0.9}\n```\n备注\n```json\n{"x": 1}\n```'
    out = parseGoalVerdict(gvText)
    assert out["parse_ok"] is True and out["achieved"] is True

    rvText = '```json\n{"findings": [], "overall_correctness": "correct"}\n```\n备注\n```json\n{"x": 1}\n```'
    out2 = parse_review_output(rvText)
    assert out2["parse_ok"] is True and out2["overall_correctness"] == "correct"
