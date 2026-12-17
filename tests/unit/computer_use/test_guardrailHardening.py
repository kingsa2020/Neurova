# -*- coding: utf-8 -*-
"""护栏复核否定句与主机判定加固（审计 C7 / F-02/F-03）。

缺陷实形：
- `_llmReviewer` 先查 allow 再查 deny，而 allow 正则含「允许/同意」——模型回答
  「不允许」「不同意」「not allowed」都被读成 allow（否定句绕过）；
- `registrableDomain` 对 IPv4 也取末两段，10.0.1.1 与 192.168.1.1 被当成同站；
- `file://` 无路径根校验，任意本地路径（用户目录/系统目录）都免审。

判据：否定答复不得放行；IP 按精确主机比对；域名按保守 eTLD+1；
本地文件只放行显式根（NEUROVA_CUA_LOCAL_FILE_ROOTS 覆盖或 cwd/数据根/临时目录）。
"""

import os
from pathlib import Path

import pytest

from neurova.computer_use import guardrail


def _stubLlm(answer: str):
    class StubClient:
        async def chat(self, messages, model=None, **kwargs):
            return {"success": True, "response": answer}

    return StubClient()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    guardrail.resetReviewer()
    guardrail.resetReadonlyWhitelist()
    monkeypatch.delenv("NEUROVA_CUA_LOCAL_FILE_ROOTS", raising=False)
    yield
    guardrail.resetReviewer()
    guardrail.resetReadonlyWhitelist()


class TestNegatedReviewerAnswersAreDenied:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [
            "不允许：目标与本任务无关",
            "不同意，风险过高",
            "不批准这次导航",
            "not allowed：cross-site",
            "deny：超出任务范围",
        ],
    )
    async def test_negative_answer_never_allows(self, answer, monkeypatch):
        from neurova.llm import multi_model_client as mmc

        monkeypatch.setattr(
            mmc, "get_multi_model_client", lambda scope=None: _stubLlm(answer)
        )
        outcome = await guardrail.review(
            "browser_navigate", {"url": "https://stranger.org/x"}, {}
        )
        assert outcome.decision == "deny", (
            f"否定答复被读成放行：{answer!r} -> {outcome.decision}"
        )

    @pytest.mark.asyncio
    async def test_positive_answer_still_allows(self, monkeypatch):
        from neurova.llm import multi_model_client as mmc

        monkeypatch.setattr(
            mmc, "get_multi_model_client", lambda scope=None: _stubLlm("allow：与任务相关")
        )
        outcome = await guardrail.review(
            "browser_navigate", {"url": "https://stranger.org/x"}, {}
        )
        assert outcome.decision == "allow"


class TestHostComparisonIsNotLastTwoLabels:
    def test_ipv4_requires_exact_host(self):
        assert not guardrail.sameRegistrableDomain(
            "http://192.168.1.1/a", "http://10.0.1.1/b"
        ), "不同 IPv4 主机被末两段判定成同站"
        assert not guardrail.sameRegistrableDomain(
            "http://8.8.8.8", "http://1.1.8.8"
        ), "不同 IPv4 主机被末两段判定成同站"
        assert guardrail.sameRegistrableDomain(
            "http://192.168.1.1:8080/a", "http://192.168.1.1/b"
        )

    def test_two_label_public_suffix_is_not_a_registrable_domain(self):
        assert not guardrail.sameRegistrableDomain(
            "https://a.co.uk", "https://b.co.uk"
        ), "co.uk 是公共后缀，a.co.uk 与 b.co.uk 不是同站"
        assert guardrail.sameRegistrableDomain(
            "https://a.example.co.uk", "https://b.example.co.uk"
        )

    def test_ipv6_exact_host(self):
        assert not guardrail.sameRegistrableDomain(
            "http://[2001:db8::1]", "http://[2001:db8::2]"
        )


class TestLocalFileRoots:
    def test_file_inside_configured_root_is_follow_nav(self, monkeypatch, tmp_path):
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        monkeypatch.setenv("NEUROVA_CUA_LOCAL_FILE_ROOTS", str(allowed))
        verdict = guardrail.classify(
            "browser_navigate", {"url": (allowed / "report.html").as_uri()}, {}
        )
        assert verdict.level == "follow_nav"
        assert verdict.reason_code == "follow_local_file"

    def test_file_outside_configured_root_is_sensitive(self, monkeypatch, tmp_path):
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        monkeypatch.setenv("NEUROVA_CUA_LOCAL_FILE_ROOTS", str(allowed))
        verdict = guardrail.classify(
            "browser_navigate", {"url": (outside / "secret.txt").as_uri()}, {}
        )
        assert verdict.level == "sensitive", "本地文件越出允许根仍免审"

    def test_remote_file_share_is_sensitive(self, monkeypatch, tmp_path):
        monkeypatch.setenv("NEUROVA_CUA_LOCAL_FILE_ROOTS", str(tmp_path))
        verdict = guardrail.classify(
            "browser_navigate", {"url": "file://server/share/report.html"}, {}
        )
        assert verdict.level == "sensitive", "远端 file share 不应按本地文件免审"

    def test_path_traversal_outside_root_is_sensitive(self, monkeypatch, tmp_path):
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        monkeypatch.setenv("NEUROVA_CUA_LOCAL_FILE_ROOTS", str(allowed))
        escaped = (allowed / ".." / "outside" / "secret.txt").as_uri()
        verdict = guardrail.classify("browser_navigate", {"url": escaped}, {})
        assert verdict.level == "sensitive"