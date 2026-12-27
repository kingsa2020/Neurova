# -*- coding: utf-8 -*-
"""post-chat 后台步骤的同步重活不得阻塞事件循环。

三条同根因命中点（都在事件循环线程执行、内部同步调用可长达数十秒的重活）：
1. `_step_record_experience` 同步调 `EvolutionFacade.record_experience` →
   `on_experience_recorded` → `_maybe_trigger_rsi` → `rsi.run_iteration()`；
   后者内含 `ShadowVerify` 子进程（subprocess.run），实测打回 ~30s 以上。
2. `_step_conflict_detection` 同步调 `memory_manager.recall()` → 语义召回对
   候选集做向量索引（实测 2480 条 ONNX 编码 ~37s）。
3. `_step_version_snapshot` 同样同步调 `memory_manager.recall()` 取相关记忆。

契约：以上同步重活必须离事件循环（to_thread），循环在等待期间仍能调度。
"""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from neurova.post_chat_pipeline import PostChatPipeline


class _SlowEvolution:
    """模拟真实 evolution：on_experience_recorded 同步 sleeps（等同触发 RSI 子进程）。"""

    def __init__(self, sleepSeconds: float = 0.4):
        self._sleepSeconds = sleepSeconds
        self.calls = []
        self.threadIds = []

    def on_experience_recorded(self, **kwargs):
        self.threadIds.append(threading.get_ident())
        self.calls.append(kwargs)
        time.sleep(self._sleepSeconds)
        return {
            "insights_count": 0,
            "tools_mentioned": [],
            "outcome": None,
            "task": kwargs.get("task", ""),
            "success": kwargs.get("success"),
            "association": 0,
            "rsi": {"triggered": False, "reason": "throttled"},
        }


class _FakeAgent:
    def __init__(self, evolution):
        self.config = SimpleNamespace(agent_id="test-agent")
        self.evolution = evolution
        self.crystallizer = None

    def _collect_tool_messages(self):
        return []


@pytest.mark.asyncio
async def test_recordExperience_runsOffEventLoop():
    evo = _SlowEvolution()
    pipe = PostChatPipeline(_FakeAgent(evo))
    loopThread = threading.get_ident()

    ticks = 0

    async def _ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.02)

    ticker = asyncio.create_task(_ticker())
    await asyncio.sleep(0)
    try:
        await pipe._step_record_experience("hi", "hello", True)
    finally:
        ticker.cancel()
        try:
            await ticker
        except asyncio.CancelledError:
            pass

    assert evo.calls, "经验记录未被调用"
    assert evo.threadIds[0] != loopThread, (
        "record_experience 仍在事件循环线程同步执行（会把事件循环冻住）"
    )
    assert ticks >= 5, f"事件循环在 record_experience 期间被阻塞（ticks={ticks}）"


class _SlowRecallMemoryManager:
    """模拟语义 recall 的同步重活（向量索引编码）。"""

    def __init__(self, sleepSeconds: float = 0.4):
        self._sleepSeconds = sleepSeconds
        self.threadIds = []
        self.calls = []

    def recall(self, query, limit=5, **kwargs):
        self.threadIds.append(threading.get_ident())
        self.calls.append((query, limit))
        time.sleep(self._sleepSeconds)
        return []

    def memoryScope(self):
        return ("n1", "u1")


async def _measureLoopTicks(coro):
    ticks = 0

    async def _ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.02)

    ticker = asyncio.create_task(_ticker())
    await asyncio.sleep(0)
    try:
        await coro
    finally:
        ticker.cancel()
        try:
            await ticker
        except asyncio.CancelledError:
            pass
    return ticks


@pytest.mark.asyncio
async def test_conflictDetection_recallRunsOffEventLoop():
    mm = _SlowRecallMemoryManager()
    agent = _FakeAgent(_SlowEvolution(0.0))
    agent.memory_manager = mm
    agent.conflict_detector = object()
    pipe = PostChatPipeline(agent)
    loopThread = threading.get_ident()

    ticks = await _measureLoopTicks(pipe._step_conflict_detection("hi", "hello"))

    assert mm.calls, "冲突检测应调用 recall"
    assert mm.threadIds[0] != loopThread, (
        "conflict_detection 的 recall 仍在事件循环线程同步执行"
    )
    assert ticks >= 5, f"事件循环在 conflict_detection recall 期间被阻塞（ticks={ticks}）"


@pytest.mark.asyncio
async def test_versionSnapshot_recallRunsOffEventLoop():
    mm = _SlowRecallMemoryManager()
    agent = _FakeAgent(_SlowEvolution(0.0))
    agent.memory_manager = mm
    agent.version_control = object()
    pipe = PostChatPipeline(agent)
    loopThread = threading.get_ident()

    ticks = await _measureLoopTicks(pipe._step_version_snapshot("hi"))

    assert mm.calls, "版本快照应调用 recall"
    assert mm.threadIds[0] != loopThread, (
        "version_snapshot 的 recall 仍在事件循环线程同步执行"
    )
    assert ticks >= 5, f"事件循环在 version_snapshot recall 期间被阻塞（ticks={ticks}）"


class _SlowPatternMiner:
    """模拟 PatternMiner 的同步 CPU 挖掘（mine/get_top_patterns）。"""

    def __init__(self, sleepSeconds: float = 0.4):
        self._sleepSeconds = sleepSeconds
        self.threadIds = []
        self.sequence_count = 1

    def add_sequence(self, sequence, success=None):
        pass

    def mine(self):
        self.threadIds.append(threading.get_ident())
        time.sleep(self._sleepSeconds)
        return []

    def get_top_patterns(self, k: int = 10):
        self.threadIds.append(threading.get_ident())
        time.sleep(self._sleepSeconds)
        return []


class _FakeGeneticEngine:
    def __init__(self):
        self.population = []

    def evolve(self):
        return []


@pytest.mark.asyncio
async def test_patternMining_mineRunsOffEventLoop():
    miner = _SlowPatternMiner()
    agent = _FakeAgent(_SlowEvolution(0.0))
    agent.evolution = SimpleNamespace(pattern_miner=miner)
    agent._collect_tool_messages = lambda: [
        {"type": "tool_call", "tool_name": "read_file", "params": {}}
    ]
    pipe = PostChatPipeline(agent)
    loopThread = threading.get_ident()

    ticks = await _measureLoopTicks(pipe._step_pattern_mining())

    assert miner.threadIds, "应调用 pattern_miner.mine()"
    assert miner.threadIds[0] != loopThread, (
        "pattern_mining 的 mine() 仍在事件循环线程同步执行"
    )
    assert ticks >= 5, f"事件循环在 pattern_mining 期间被阻塞（ticks={ticks}）"


@pytest.mark.asyncio
async def test_geneticEvolution_topPatternsRunsOffEventLoop():
    miner = _SlowPatternMiner()
    agent = _FakeAgent(_SlowEvolution(0.0))
    agent.evolution = SimpleNamespace(
        pattern_miner=miner,
        genetic_engine=_FakeGeneticEngine(),
        tool_weights=None,
    )
    pipe = PostChatPipeline(agent)
    loopThread = threading.get_ident()

    ticks = await _measureLoopTicks(pipe._step_genetic_evolution())

    assert miner.threadIds, "应调用 pattern_miner.get_top_patterns()"
    assert miner.threadIds[0] != loopThread, (
        "genetic_evolution 的 get_top_patterns() 仍在事件循环线程同步执行"
    )
    assert ticks >= 5, f"事件循环在 genetic_evolution 期间被阻塞（ticks={ticks}）"
