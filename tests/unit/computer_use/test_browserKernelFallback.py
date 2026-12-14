# -*- coding: utf-8 -*-
"""Playwright 内核缺失时的系统浏览器回退（2026-12-14 live-verify 阻塞项）。

本机 Playwright 缓存没有 chromium 内核，但系统装了 Edge；`chromium.launch()`
直接报 “Executable doesn't exist”。如果只报错不尝试系统通道，浏览器工具在这类
机器上等于不可用，而用户已经装有可用浏览器。

约定：
- 未显式配置 channel 时，先按内置内核启动；仅当失败被诊断为“内核缺失”才回退
  系统通道（msedge → chrome），其它启动错误原样失败，不掩盖；
- 显式配置 channel 时只按配置启动，不偷偷换通道；
- 全部通道都失败时保留**内置内核缺失**的原始分诊（install chromium 的补救指引
  不能丢）。
"""

import pytest

pytest.importorskip("playwright")

from neurova.computer_use.browser_manager import PlaywrightBackend


class _FakePage:
    async def close(self):
        return None


class _FakeContext:
    async def new_page(self):
        return _FakePage()


class _FakeBrowser:
    def __init__(self, channel=""):
        self.channel = channel

    async def close(self):
        return None


class _FakeChromium:
    def __init__(self, behavior):
        self._behavior = behavior
        self.calls = []

    async def launch(self, **kwargs):
        self.calls.append(kwargs)
        return self._behavior(kwargs)


class _FakeStarter:
    def __init__(self, playwright):
        self._playwright = playwright

    async def start(self):
        return self._playwright


class _FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium


def _kernelMissing():
    raise RuntimeError(
        "BrowserType.launch: Executable doesn't exist at "
        r"C:\Users\x\AppData\Local\ms-playwright\chromium_headless_shell-1243\chrome-headless-shell.exe"
    )


def _installBackend(monkeypatch, chromium):
    fake = _FakePlaywright(chromium)

    import playwright.async_api as playwright_api

    monkeypatch.setattr(playwright_api, "async_playwright", lambda: _FakeStarter(fake))

    async def fakeContext(self):
        return _FakeContext()

    monkeypatch.setattr(PlaywrightBackend, "_contextForOwner", fakeContext)
    monkeypatch.setattr(PlaywrightBackend, "_register_tab", lambda self, page: None)


@pytest.mark.asyncio
async def test_bundledKernelMissingFallsBackToSystemEdge(monkeypatch):
    def behavior(kwargs):
        if "channel" not in kwargs:
            _kernelMissing()
        if kwargs["channel"] == "msedge":
            return _FakeBrowser("msedge")
        raise RuntimeError("Chromium distribution 'chrome' is not found")

    chromium = _FakeChromium(behavior)
    _installBackend(monkeypatch, chromium)

    backend = PlaywrightBackend(config={"headless": True})
    assert await backend.initialize() is True
    assert chromium.calls[0] == {"headless": True}
    assert chromium.calls[1]["channel"] == "msedge"
    assert backend.initFailure is None


@pytest.mark.asyncio
async def test_explicitChannelIsRespectedWithoutFallback(monkeypatch):
    chromium = _FakeChromium(lambda kwargs: _FakeBrowser(kwargs.get("channel", "")))
    _installBackend(monkeypatch, chromium)

    backend = PlaywrightBackend(
        config={"backends": {"playwright": {"channel": "msedge"}}}
    )
    assert await backend.initialize() is True
    assert len(chromium.calls) == 1
    assert chromium.calls[0]["channel"] == "msedge"


@pytest.mark.asyncio
async def test_nonKernelStartupErrorDoesNotProbeSystemChannels(monkeypatch):
    def behavior(kwargs):
        raise RuntimeError("playwright driver crashed")

    chromium = _FakeChromium(behavior)
    _installBackend(monkeypatch, chromium)

    backend = PlaywrightBackend(config={"headless": True})
    assert await backend.initialize() is False
    assert chromium.calls == [{"headless": True}]
    assert (backend.initFailure or {}).get("missing") == "startup"


@pytest.mark.asyncio
async def test_allFallbacksFailKeepsInstallRemediation(monkeypatch):
    def behavior(kwargs):
        if "channel" not in kwargs:
            _kernelMissing()
        raise RuntimeError("distribution not found")

    chromium = _FakeChromium(behavior)
    _installBackend(monkeypatch, chromium)

    backend = PlaywrightBackend(config={"headless": True})
    assert await backend.initialize() is False
    assert [c.get("channel") for c in chromium.calls] == [None, "msedge", "chrome"]
    assert (backend.initFailure or {}).get("missing") == "browser-kernel"


@pytest.mark.asyncio
async def test_nestedHeadlessConfigIsHonored(monkeypatch):
    chromium = _FakeChromium(lambda kwargs: _FakeBrowser())
    _installBackend(monkeypatch, chromium)

    backend = PlaywrightBackend(
        config={"backends": {"playwright": {"headless": False}}}
    )
    assert await backend.initialize() is True
    assert chromium.calls[0]["headless"] is False
