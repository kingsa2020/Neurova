# -*- coding: utf-8 -*-
"""导航护栏本地文件档：``file://`` 不是"跨站"，不许按跨站复核拦死。

事故出处（2026-12-14 电脑操作面板）：agent 用 ``browser_tab_open`` 打开自己在
工作区生成的本地 HTML 报告（``file:///E:/.../2026-12-14_AI日报.html``），
``classify`` 把它判成"跨站导航（非同站且非已见链接）"，再交 LLM 复核；
复核超时/熔断 → fail-closed 拒绝。本地文件没有"站"的概念，按跨站处理等于把
本地预览永久锁死——而它恰恰是 agent 产出报告的收尾动作。

边界：只给 ``file:`` 开免审档；``javascript:`` / ``data:`` / ``ftp:`` 等其余
scheme 仍走 sensitive 复核，不借这次修复扩大放行面。
"""

from pathlib import Path

import pytest

from neurova.computer_use import guardrail

#: 允许根（cwd）内的本地报告路径——file:// 只放行显式允许根，见审计 C7。
REPORT_URL = (Path.cwd() / "report.html").as_uri()


@pytest.fixture(autouse=True)
def guardrailClean():
    guardrail.resetReviewer()
    guardrail.resetReadonlyWhitelist()
    yield
    guardrail.resetReviewer()
    guardrail.resetReadonlyWhitelist()


class TestLocalFileClassification:
    def test_fileUrlFromBlankPageIsFollowNav(self):
        verdict = guardrail.classify(
            "browser_navigate", {"url": REPORT_URL}, {}
        )
        assert verdict.level == "follow_nav"
        assert verdict.reason_code == "follow_local_file"

    def test_fileUrlFromWebsiteIsFollowNav(self):
        ctx = {"currentUrl": "https://portal.example.com/inbox", "seenLinks": set()}
        verdict = guardrail.classify(
            "open_target", {"url": REPORT_URL}, ctx
        )
        assert verdict.level == "follow_nav"
        assert verdict.reason_code == "follow_local_file"

    def test_remoteUrlIsStillSensitive(self):
        verdict = guardrail.classify(
            "browser_navigate", {"url": "https://stranger.org/x"}, {}
        )
        assert verdict.level == "sensitive"

    @pytest.mark.parametrize(
        "url",
        [
            "javascript:alert(1)",
            "data:text/html,<h1>x</h1>",
            "ftp://example.com/report.html",
        ],
    )
    def test_otherSchemesAreNotWidened(self, url):
        assert guardrail.classify("browser_navigate", {"url": url}, {}).level == "sensitive"


class _ManagerStub:
    """最小 manager：无活动后端（currentUrl 取空），已见链接册可懒建。"""

    _active_backend = None


class TestLocalFileNavigationSeam:
    @pytest.mark.asyncio
    async def test_navigationRefusalDoesNotConsultReviewerForFileUrl(self):
        calls: list = []

        async def reviewer(action, params, context):
            calls.append((action, params))
            return "deny"

        guardrail.setReviewer(reviewer)
        refusal = await guardrail.navigationRefusal(
            _ManagerStub(), REPORT_URL
        )
        assert refusal is None
        assert calls == []

    @pytest.mark.asyncio
    async def test_navigationRefusalStillConsultsReviewerForRemoteUrl(self):
        calls: list = []

        async def reviewer(action, params, context):
            calls.append((action, params))
            return "deny"

        guardrail.setReviewer(reviewer)
        refusal = await guardrail.navigationRefusal(
            _ManagerStub(), "https://stranger.org/x"
        )
        assert refusal is not None
        assert "导航被护栏拒绝" in refusal.error
        assert len(calls) == 1
