# -*- coding: utf-8 -*-
"""P1-6 回归：生成参考媒体 URL 出站安全与大小/超时上限。

根因：generation 端点 `_validate_ref_images` 对 http(s)/data 直接放行，
protocols `media_to_data_url` 读取本地文件无上限，`_get_binary` 直用 aiohttp
无 SSRF 逐跳校验与体积/超时限制。覆盖内网 URL、元数据地址、超大文件/响应、
重定向到内网、以及视频 last_frame 同根因入口。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from neurova.llm.generators import protocols as proto


class TestMediaToDataUrlSafety:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/ref.png",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/ref.png",
            "http://localhost/ref.png",
            "http://[::1]/ref.png",
            "ftp://example.com/ref.png",
            "file:///C:/Windows/system.ini",
        ],
    )
    def testRejectsPrivateMetadataAndNonHttpUrls(self, url):
        with pytest.raises(ValueError):
            proto.media_to_data_url(url)

    def testEnforcesLocalFileSizeLimit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(proto, "MAX_MEDIA_REFERENCE_BYTES", 8)
        p = tmp_path / "ref.png"
        p.write_bytes(b"123456789")
        with pytest.raises(ValueError, match="上限"):
            proto.media_to_data_url(str(p))
        p.write_bytes(b"1234")
        assert proto.media_to_data_url(str(p)).startswith("data:image/png;base64,")

    def testEnforcesDataUrlSizeLimit(self, monkeypatch):
        monkeypatch.setattr(proto, "MAX_MEDIA_REFERENCE_BYTES", 8)
        good = "data:image/png;base64," + "AAAA"
        assert proto.media_to_data_url(good) == good
        oversized = "data:image/png;base64," + "A" * 16
        with pytest.raises(ValueError, match="上限"):
            proto.media_to_data_url(oversized)


class TestValidateRefImagesSafety:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/ref.png",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.5/ref.png",
            "http://localhost/ref.png",
            "http://[::1]/ref.png",
        ],
    )
    def testRejectsPrivateAndMetadataUrls(self, url, monkeypatch):
        from neurova.api.endpoints import generation as gen_ep

        with pytest.raises(HTTPException) as ei:
            gen_ep._validate_ref_images([url])
        assert ei.value.status_code == 400

    def testRejectsOversizedDataUrl(self, monkeypatch):
        from neurova.api.endpoints import generation as gen_ep

        monkeypatch.setattr(proto, "MAX_MEDIA_REFERENCE_BYTES", 8)
        with pytest.raises(HTTPException) as ei:
            gen_ep._validate_ref_images(["data:image/png;base64," + "A" * 16])
        assert ei.value.status_code == 400

    def testAcceptsPublicUrlAndSmallDataUrl(self):
        from neurova.api.endpoints import generation as gen_ep

        gen_ep._validate_ref_images([
            "https://example.com/a.png",
            "data:image/png;base64,AA",
        ])


class TestGetBinarySafety:
    def testUsesSafeFetchWithSizeAndTimeoutBounds(self, monkeypatch):
        import neurova.security.safe_fetch as safe_fetch_module

        seen = {}

        def fakeSafeFetch(url, **kwargs):
            seen["url"] = url
            seen.update(kwargs)
            return SimpleNamespace(content=b"BYTES")

        monkeypatch.setattr(safe_fetch_module, "safe_fetch", fakeSafeFetch)

        class _BombSession:
            def __init__(self, *a, **k):
                raise AssertionError("_get_binary 不得直用 aiohttp")

        monkeypatch.setattr(proto.aiohttp, "ClientSession", _BombSession)
        out = asyncio.run(proto._get_binary("https://example.com/x.mp4", timeout=9999.0))
        assert out == b"BYTES"
        assert seen["max_bytes"] == proto.MAX_MEDIA_DOWNLOAD_BYTES
        assert 0 < seen["timeout"] <= proto.MAX_MEDIA_DOWNLOAD_TIMEOUT

    def testRejectsPrivateUrlAndRedirectToPrivate(self, monkeypatch):
        import neurova.http_fetch as http_fetch
        import neurova.security.safe_fetch as safe_fetch_module
        from neurova.security.safe_fetch import SSRFBlockedError

        class _BombSession:
            def __init__(self, *a, **k):
                raise AssertionError("_get_binary 不得直用 aiohttp")

        monkeypatch.setattr(proto.aiohttp, "ClientSession", _BombSession)

        def fakeResolve(url, **kwargs):
            if "127.0.0.1" in url or "169.254.169.254" in url:
                raise ValueError("目标地址被禁止")
            return SimpleNamespace(
                scheme="https", host="example.com", port=443,
                addresses=("93.184.216.34",), directConnectable=True,
            )

        monkeypatch.setattr(safe_fetch_module, "resolvePublicUrl", fakeResolve)
        with pytest.raises(SSRFBlockedError):
            asyncio.run(proto._get_binary("http://127.0.0.1/secret"))

        calls = []

        def fakeOnce(url, **kwargs):
            calls.append(url)
            return http_fetch.HopResult(
                status=302,
                headers={"location": "http://169.254.169.254/latest/meta-data/"},
                content=b"",
                location="http://169.254.169.254/latest/meta-data/",
            )

        monkeypatch.setattr(http_fetch, "request_once", fakeOnce)
        with pytest.raises(SSRFBlockedError):
            asyncio.run(proto._get_binary("https://example.com/redirect"))
        assert calls == ["https://example.com/redirect"], "重定向到内网前不得发出第二跳"

    def testRejectsOversizedPayload(self, monkeypatch):
        import neurova.http_fetch as http_fetch
        import neurova.security.safe_fetch as safe_fetch_module
        from neurova.security.safe_fetch import PayloadTooLargeError

        monkeypatch.setattr(proto, "MAX_MEDIA_DOWNLOAD_BYTES", 8)
        monkeypatch.setattr(
            safe_fetch_module,
            "resolvePublicUrl",
            lambda url, **kw: SimpleNamespace(
                scheme="https", host="example.com", port=443,
                addresses=("93.184.216.34",), directConnectable=True,
            ),
        )

        def fakeOnce(url, **kwargs):
            max_bytes = kwargs.get("max_bytes")
            if max_bytes is not None:
                raise PayloadTooLargeError(f"响应体超过上限 {max_bytes} 字节")
            return http_fetch.HopResult(status=200, headers={}, content=b"ok", location=None)

        monkeypatch.setattr(http_fetch, "request_once", fakeOnce)
        with pytest.raises(PayloadTooLargeError):
            asyncio.run(proto._get_binary("https://example.com/big.mp4"))


class TestVideoEndpointLastFrameValidation:
    def testRejectsOutsideLocalLastFrame(self, tmp_path, monkeypatch):
        from neurova.api.endpoints import generation as gen_ep
        from neurova.llm.generators import protocols as proto_mod
        from neurova.llm.generators import runtime as gen_runtime
        from neurova.llm.generators import task_ledger as ledger_mod
        from neurova.llm.generators.protocols import ProtocolCredentials
        from neurova.llm.generators.task_ledger import GenerationTaskLedger

        app = FastAPI()
        app.include_router(gen_ep.router, prefix="/api/v1/generation")
        from neurova.api.deps import get_current_user as _gcu

        app.dependency_overrides[_gcu] = lambda: {
            "user_id": "tuser", "username": "tuser", "role": "admin", "neuser_id": "tuser",
        }
        led = GenerationTaskLedger(path=str(tmp_path / "tasks.json"))
        monkeypatch.setattr(ledger_mod, "_ledger", led)
        monkeypatch.setattr(
            gen_runtime,
            "resolve_generation_creds",
            lambda hint, model, pid, ak, bu, db, scope=None: ProtocolCredentials(
                api_key="k", base_url="https://example.com", model="wan", protocol=hint,
            ),
        )

        async def fake_submit(creds, prompt, **kw):
            return {"task_id": "t1", "poll_url": "https://example.com/tasks/t1"}

        monkeypatch.setattr(proto_mod, "submit_video", fake_submit)
        client = TestClient(app)
        resp = client.post(
            "/api/v1/generation/video",
            json={
                "prompt": "p",
                "last_frame": "C:/Windows/system.ini",
                "api_key": "k",
                "base_url": "https://example.com",
            },
        )
        assert resp.status_code == 400
        assert "允许目录" in resp.json()["detail"] or "ref_images" in resp.json()["detail"]
