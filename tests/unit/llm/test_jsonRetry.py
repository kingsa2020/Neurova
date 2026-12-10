# -*- coding: utf-8 -*-
"""chatJsonWithRetry：空返回重试、response_format 降级、客户端 fallback。"""
import asyncio
from types import SimpleNamespace

from neurova.llm.json_retry import chatJsonWithRetry


def run(coro):
    return asyncio.run(coro)


class FakeClient:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def chat(self, messages, **kwargs):
        self.calls.append(dict(kwargs))
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(content=out)


def test_emptyRetryThenJson():
    client = FakeClient(["", '{"ok": true}'])
    out = run(chatJsonWithRetry([client], "p", attemptsPerClient=2))
    assert out == '{"ok": true}'
    assert len(client.calls) == 2
    assert client.calls[0].get("response_format") == {"type": "json_object"}


def test_fallsBackToSecondClient():
    first = FakeClient(["", ""])
    second = FakeClient(['{"ok": true}'])
    out = run(chatJsonWithRetry([first, second], "p", attemptsPerClient=1))
    assert out == '{"ok": true}'
    assert len(second.calls) == 1


def test_responseFormatFalseOmitsKwarg():
    client = FakeClient(['{"ok": true}'])
    run(chatJsonWithRetry([client], "p", responseFormat=False))
    assert "response_format" not in client.calls[0]


def test_typeErrorOnFormatRetriesWithout():
    class Strict(FakeClient):
        async def chat(self, messages, **kwargs):
            self.calls.append(dict(kwargs))
            if "response_format" in kwargs:
                raise TypeError("unsupported response_format")
            return SimpleNamespace(content='{"ok": true}')

    client = Strict([])
    out = run(chatJsonWithRetry([client], "p", attemptsPerClient=1))
    assert out == '{"ok": true}'
    assert any("response_format" not in c for c in client.calls)


def test_validateRejectsNonJson():
    client = FakeClient(["not json", '{"ok": true}'])
    out = run(chatJsonWithRetry(
        [client], "p", attemptsPerClient=2,
        validate=lambda text: text.lstrip().startswith("{"),
    ))
    assert out == '{"ok": true}'


def test_allFailReturnsEmpty():
    client = FakeClient(["", RuntimeError("down")])
    out = run(chatJsonWithRetry([client], "p", attemptsPerClient=2))
    assert out == ""
