# -*- coding: utf-8 -*-
"""LLM E-27：request_once 非幂等请求 curl 异常不得回落 urllib 重发。"""
from __future__ import annotations

import pytest

from neurova import http_fetch
from neurova.http_fetch import HopResult


def _stub(monkeypatch, curlBehavior, urllibBehavior):
    calls = []

    def fakeCurl(*args, **kwargs):
        calls.append(("curl", args[1]))
        outcome = curlBehavior(*args, **kwargs)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def fakeUrllib(*args, **kwargs):
        calls.append(("urllib", args[1]))
        outcome = urllibBehavior(*args, **kwargs)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(http_fetch, "_curl_once", fakeCurl)
    monkeypatch.setattr(http_fetch, "_urllib_once", fakeUrllib)
    return calls


def testPostCurlErrorDoesNotFallbackToUrllib(monkeypatch):
    calls = _stub(
        monkeypatch,
        lambda *a, **k: RuntimeError("connection reset after body sent"),
        lambda *a, **k: pytest.fail("POST 已发出后不得再经 urllib 重发"),
    )
    with pytest.raises(RuntimeError, match="connection reset"):
        http_fetch.request_once(
            "https://public.example/hook", method="POST", data=b'{"a":1}',
        )
    assert calls == [("curl", "POST")]


def testGetCurlErrorStillFallsBackToUrllib(monkeypatch):
    expected = HopResult(200, {}, b"ok", None)
    calls = _stub(monkeypatch, lambda *a, **k: RuntimeError("curl transient"), lambda *a, **k: expected)
    result = http_fetch.request_once("https://public.example/x", method="GET")
    assert result is expected
    assert calls == [("curl", "GET"), ("urllib", "GET")]


def testImportErrorFallsBackForPostBecauseNothingSent(monkeypatch):
    expected = HopResult(200, {}, b"ok", None)
    calls = _stub(monkeypatch, lambda *a, **k: ImportError("no curl"), lambda *a, **k: expected)
    result = http_fetch.request_once("https://public.example/post", method="POST", data=b"x")
    assert result is expected
    assert calls == [("curl", "POST"), ("urllib", "POST")]
