# -*- coding: utf-8 -*-
"""E03：湖仓/HTTP 适配器的异步拉取与健康检查不得阻塞事件循环。

慢本地服务 + 20ms 心跳证明请求期间事件循环可调度；另覆盖客户端关闭/重启、
取消、超时与 probeHealth 临时适配器关闭。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from neurova.knowledge.enterprise.connectors_lakehouse import (
    HttpPullAdapter,
    SapOdataAdapter,
    SnowflakeAdapter,
    UnityCatalogAdapter,
)


class SlowServer:
    def __init__(self, delay: float = 0.12) -> None:
        self.delay = delay
        self.requestCount = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requestCount += 1
                time.sleep(outer.delay)
                if self.path.startswith("/api/2.0/unity-catalog/"):
                    payload = {"rows": [{"id": 1}]}
                elif self.path.startswith("/queries"):
                    payload = {"rows": [{"id": 1}]}
                elif self.path.startswith("/OrdersSet"):
                    payload = {"value": [{"id": 1}]}
                else:
                    payload = {"rows": [{"id": 1}]}
                body = json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

            def log_message(self, format, *args):  # noqa: A002
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


@pytest.fixture(autouse=True)
def lakehouseCredential(monkeypatch):
    monkeypatch.setenv("E03_TEST_TOKEN", "tok")


def _descriptor(adapterClass, base: str, **extra):
    if adapterClass is UnityCatalogAdapter:
        data = {"sourceType": "unity_catalog", "credential_env": "E03_TEST_TOKEN",
                "base_url": base, "table": "main.t"}
    elif adapterClass is SnowflakeAdapter:
        data = {"sourceType": "snowflake", "credential_env": "E03_TEST_TOKEN",
                "base_url": base, "query": "SELECT id FROM t",
                "watermark_column": "id"}
    elif adapterClass is SapOdataAdapter:
        data = {"sourceType": "sap_odata", "credential_env": "E03_TEST_TOKEN",
                "base_url": base, "entity_set": "OrdersSet"}
    else:
        data = {"sourceType": "http_pull", "credential_env": "E03_TEST_TOKEN",
                "url": base + "/rows"}
    data.update(extra)
    return data


ADAPTER_CLASSES = [UnityCatalogAdapter, SnowflakeAdapter, SapOdataAdapter, HttpPullAdapter]


@pytest.mark.parametrize("adapterClass", ADAPTER_CLASSES)
def testFetchBatchDoesNotBlockEventLoop(adapterClass):
    async def scenario(adapter):
        ticks = 0
        maxGap = 0.0
        loop = asyncio.get_running_loop()
        last = loop.time()

        async def heartbeat():
            nonlocal ticks, maxGap, last
            while True:
                await asyncio.sleep(0.02)
                now = loop.time()
                maxGap = max(maxGap, now - last)
                last = now
                ticks += 1

        task = asyncio.create_task(heartbeat())
        try:
            batch = await adapter.fetchBatch(None, 10)
        finally:
            task.cancel()
            await adapter.close()
        maxGap = max(maxGap, loop.time() - last)
        return ticks, maxGap, batch

    with SlowServer(delay=0.12) as server:
        adapter = adapterClass(_descriptor(adapterClass, server.base), "slow-fetch", "default")
        ticks, maxGap, batch = asyncio.run(scenario(adapter))
    assert batch.rows, "拉取应返回行"
    assert ticks >= 4, f"事件循环被同步请求阻塞：120ms 内只触发 {ticks} 次心跳"
    assert maxGap < 0.6, f"事件循环出现 {maxGap:.3f}s 停顿（含客户端初始化）"


@pytest.mark.parametrize("adapterClass", ADAPTER_CLASSES)
def testHealthDoesNotBlockEventLoop(adapterClass):
    async def scenario(adapter):
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.02)
                ticks += 1

        task = asyncio.create_task(heartbeat())
        try:
            health = await adapter.health()
        finally:
            task.cancel()
            await adapter.close()
        return ticks, health

    with SlowServer(delay=0.12) as server:
        adapter = adapterClass(_descriptor(adapterClass, server.base), "slow-health", "default")
        ticks, health = asyncio.run(scenario(adapter))
    assert health.status == "ok"
    assert ticks >= 4, f"健康检查阻塞事件循环：120ms 内只触发 {ticks} 次心跳"


def testCloseReleasesClientAndAllowsReuse():
    async def scenario(adapter):
        batch = await adapter.fetchBatch(None, 10)
        client = adapter._client
        assert batch.rows
        assert client is not None and not client.is_closed
        await adapter.close()
        assert client.is_closed
        assert adapter._client is None
        await adapter.close()
        again = await adapter.fetchBatch(None, 10)
        assert again.rows
        assert adapter._client is not client and not adapter._client.is_closed
        await adapter.close()

    with SlowServer(delay=0.01) as server:
        adapter = HttpPullAdapter(
            _descriptor(HttpPullAdapter, server.base), "close-source", "default")
        asyncio.run(scenario(adapter))


def testCancellationInterruptsRequest():
    with SlowServer(delay=0.01) as server:
        adapter = HttpPullAdapter(
            _descriptor(HttpPullAdapter, server.base), "cancel-source", "default")

        async def scenario():
            await adapter.fetchBatch(None, 10)  # 预热客户端，单测取消本身
            server.delay = 0.6
            started = time.perf_counter()
            task = asyncio.create_task(adapter.fetchBatch(None, 10))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            elapsed = time.perf_counter() - started
            await adapter.close()
            return elapsed

        elapsed = asyncio.run(scenario())
    assert elapsed < 0.35, f"取消未能中断在途请求，耗时 {elapsed:.3f}s"


def testTimeoutRaisesAndHealthReportsTimeout():
    with SlowServer(delay=0.01) as server:
        adapter = HttpPullAdapter(
            _descriptor(HttpPullAdapter, server.base, timeout_seconds=0.05),
            "timeout-source", "default")

        async def scenario():
            await adapter.fetchBatch(None, 10)  # 预热客户端，timeout=0.05 下 10ms 响应可过
            server.delay = 0.5
            started = time.perf_counter()
            with pytest.raises(httpx.TimeoutException):
                await adapter.fetchBatch(None, 10)
            fetchElapsed = time.perf_counter() - started
            health = await adapter.health()
            await adapter.close()
            return fetchElapsed, health

        fetchElapsed, health = asyncio.run(scenario())
    assert fetchElapsed < 0.3
    assert health.status == "error"
    assert "timeout" in health.reason.lower() or "timed out" in health.reason.lower()


def testProbeHealthClosesTemporaryAdapter(monkeypatch):
    from neurova.knowledge.enterprise import registry as registryMod

    closed = []

    class ProbeAdapter:
        def __init__(self, fail=False):
            self.fail = fail

        async def health(self):
            if self.fail:
                raise RuntimeError("probe boom")
            return SimpleNamespace(status="ok", reason="")

        async def close(self):
            closed.append(self.fail)

    for fail in (False, True):
        ingestor = registryMod.EnterpriseIngestor(store=object())
        monkeypatch.setattr(
            ingestor, "loadConfig",
            lambda tenant, source: {
                "descriptor": {"sourceType": "http_pull", "url": "http://127.0.0.1:1/rows"},
                "enabled": True,
            },
        )
        monkeypatch.setattr(registryMod, "buildAdapter",
                            lambda *args, _fail=fail, **kwargs: ProbeAdapter(fail=_fail))
        result = asyncio.run(ingestor.probeHealth("default", "probe-src"))
        if fail:
            assert result["status"] == "error"
        else:
            assert result["status"] == "ok"
    assert closed == [False, True], "probeHealth 必须关闭每次探测创建的临时适配器"
