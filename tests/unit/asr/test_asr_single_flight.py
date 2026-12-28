# -*- coding: utf-8 -*-
"""ASR 冷加载单飞判据。

审计 §2.3-2：`prepareAsrTranscriber` 的 `wait_for` 超时只应放弃等待，底层
加载（非可取消线程）继续，后续 `ensureLoaded` 复用同一份加载而不是再启第二份
模型加载；单飞状态不得跨事件循环复用 `asyncio.Lock`（「bound to a different
event loop」），`prepareAsrTranscriber` 也不得在进锁前预读 `_lazy_pending`。
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from neurova.asr.manager import ASRManager


class _StubEngine:
    def __init__(self):
        self._initialized = True

    @property
    def is_initialized(self):
        return self._initialized

    async def initialize(self):
        return True

    async def transcribe(self, audio_bytes, **kwargs):
        return {"text": "stub"}

    async def shutdown(self):
        return None


def _installSlowInit(monkeypatch):
    """「底层加载在线程里阻塞、不可被取消」替身（复现 to_thread 语义）。"""
    from neurova.core.thread_pool import get_thread_pool

    calls = []
    release = threading.Event()

    async def slowInit(self, engineName):
        calls.append(engineName)
        loop = asyncio.get_running_loop()
        pool = get_thread_pool(max_workers=1, name="asr-singleflight-test")
        await loop.run_in_executor(pool, release.wait, 5)
        self._engine = _StubEngine()
        self._engine_name = engineName
        self._initialized = True
        self._available_engines[engineName] = True
        return True

    monkeypatch.setattr(ASRManager, "_initialize_engine", slowInit)
    manager = ASRManager()
    asyncio.run(manager.initialize())
    return manager, calls, release


def test_timeoutOnlyAbandonsWaitAndNextCallReusesInFlightLoad(monkeypatch):
    """首呼等待超时后底层加载继续；后续 ensureLoaded 复用同一份加载（不重复启动）。"""
    manager, calls, release = _installSlowInit(monkeypatch)
    try:
        with pytest.raises(asyncio.TimeoutError):
            asyncio.run(asyncio.wait_for(manager.ensureLoaded(), timeout=0.05))
        assert calls == ["mock"], "首次等待超时前应已启动一次加载"
        assert manager._lazy_pending is True, "底层未完成前待载标记不得清除"

        async def second():
            task = asyncio.create_task(manager.ensureLoaded())
            await asyncio.sleep(0.05)
            # 关键判据：第二次入调用不得再启一份底层加载
            assert calls == ["mock"], f"超时后重复启动了加载: {calls}"
            release.set()
            return await asyncio.wait_for(task, timeout=5)

        assert asyncio.run(second()) is True
        assert calls == ["mock"]
        assert manager._lazy_pending is False
        assert manager.is_initialized is True
    finally:
        release.set()


def test_concurrentEnsureLoadedAcrossEventLoopsStartsOneLoad(monkeypatch):
    """同循环并发后再从另一事件循环首呼：共享同一份加载，不得跨循环锁冲突。"""
    manager, calls, release = _installSlowInit(monkeypatch)
    results = {}
    errors = []

    def runLoop(key, contendInSameLoop):
        async def scenario():
            if contendInSameLoop:
                # 同循环两路并发让旧 asyncio.Lock 绑定本循环，复现跨循环争用风险
                first = asyncio.create_task(manager.ensureLoaded())
                await asyncio.sleep(0.02)
                second = asyncio.create_task(manager.ensureLoaded())
                await asyncio.sleep(0.02)
                return await asyncio.gather(first, second)
            return [await asyncio.wait_for(manager.ensureLoaded(), timeout=5)]

        try:
            results[key] = asyncio.run(asyncio.wait_for(scenario(), timeout=4))
        except BaseException as exc:  # noqa: BLE001 - 测试记录红态异常
            errors.append((key, repr(exc)))

    try:
        firstThread = threading.Thread(target=runLoop, args=(0, True))
        firstThread.start()
        for _ in range(150):
            if len(calls) >= 1:
                break
            threading.Event().wait(0.01)
        threading.Event().wait(0.08)
        secondThread = threading.Thread(target=runLoop, args=(1, False))
        secondThread.start()
        threading.Event().wait(0.15)
        release.set()
        firstThread.join(timeout=6)
        secondThread.join(timeout=6)
        assert not errors, f"跨事件循环等待抛错（旧锁 bound to a different event loop）: {errors}"
        assert calls == ["mock"], f"跨事件循环并发首呼重复加载: {calls}"
        assert results == {0: [True, True], 1: [True]}, f"跨事件循环等待结果异常: {results}"
    finally:
        release.set()


def test_prepareAsrTranscriberDelegatesToEnsureLoadedWithoutLazyPrecheck(monkeypatch):
    """预热入口只看公开 ensureLoaded；不在锁外预读私有 `_lazy_pending`（TOCTOU）。"""
    from neurova.channels import voice_ingress

    calls = []

    class _Mgr:
        # 故意不暴露 _lazy_pending：判定权在 ensureLoaded 单飞入口
        async def ensureLoaded(self):
            calls.append(True)
            return True

        async def transcribe(self, audio_bytes, **kwargs):
            return {"text": ""}

    mgr = _Mgr()
    asyncio.run(voice_ingress.prepareAsrTranscriber(mgr.transcribe))
    assert calls == [True]


def test_failedLoadRetriesOnNextEnsureLoaded(monkeypatch):
    """底层加载失败后仍允许下次重试（不把一次失败钉成永久失败）。"""
    mockAttempts = []

    async def failInit(self, engineName):
        if engineName == "mock":
            mockAttempts.append(engineName)
        self._available_engines[engineName] = False
        return False

    monkeypatch.setattr(ASRManager, "_initialize_engine", failInit)
    manager = ASRManager()
    asyncio.run(manager.initialize())
    assert asyncio.run(manager.ensureLoaded()) is False
    firstCount = len(mockAttempts)
    assert firstCount >= 1
    assert asyncio.run(manager.ensureLoaded()) is False
    assert len(mockAttempts) == firstCount * 2, "失败后下一次 ensureLoaded 应重新尝试加载"


def test_loadedEngineEnsureLoadedIsNoOp(monkeypatch):
    """已加载引擎的 ensureLoaded 快速返回，不再启动加载。"""
    attempts = []

    async def okInit(self, engineName):
        attempts.append(engineName)
        self._engine = _StubEngine()
        self._engine_name = engineName
        self._initialized = True
        return True

    monkeypatch.setattr(ASRManager, "_initialize_engine", okInit)
    manager = ASRManager()
    asyncio.run(manager.initialize())
    assert asyncio.run(manager.ensureLoaded()) is True
    assert asyncio.run(manager.ensureLoaded()) is True
    assert attempts == ["mock"]