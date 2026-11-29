# -*- coding: utf-8 -*-
"""A2（reference_ag 加固批）：远程高危工具操作幂等缓存。

验收（计划 §2 A2）：
- 缓存模块：键段 `(tenantId, sessionKey, operationId)`——跨租户不串账；
  同 ID 同参命中、同 ID 异参冲突（operation_conflict / retry=never）、
  TTL 过期后重新执行、LRU 有界淘汰；
- 词表：operation_conflict 进 REFUSAL_CODES 且建议=never（守卫
  test_action_result_retry_contract 自动咬合，这里再钉方向）；
- 主管道接入（真 Agent 执行器）：高危工具携带 operation_id 时，同 ID 同参
  二次调用返回缓存结果（cached=True）且真实执行体只跑一次；不携带
  operation_id 的调用走原路径零变化。
"""

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import operation_cache as oc


class TestVocabulary:
    def test_operation_conflict_registered_with_never(self):
        assert "operation_conflict" in ar.REFUSAL_CODES
        assert ar.REFUSAL_RETRY_ADVICE["operation_conflict"] == "never"
        assert ar.refused("shell", "operation_conflict")["retry"] == "never"


class TestCacheModule:
    def setup_method(self):
        oc.resetForTest()
        oc._setClockForTest(lambda: 0.0)

    def teardown_method(self):
        oc.resetForTest()
        oc._setClockForTest(None)

    def test_hit_same_id_same_params(self):
        oc.storeOperation("t1", "sess", "op-1", oc.paramsHash("computer_shell", {"command": "echo"}), {"success": True, "stdout": "x"})
        hit = oc.checkOperation("t1", "sess", "computer_shell", "op-1", oc.paramsHash("computer_shell", {"command": "echo"}))
        assert hit is not None
        assert hit["result"]["stdout"] == "x"

    def test_cross_tenant_no_leak(self):
        """租户隔离：T1 存入后 T2 同会话键同 ID 必须未命中（fail-closed）。"""
        oc.storeOperation("t1", "sess", "op-1", "hashA", {"success": True})
        assert oc.checkOperation("t2", "sess", "computer_shell", "op-1", "hashA") is None
        assert oc.checkOperation(None, "sess", "computer_shell", "op-1", "hashA") is None

    def test_cross_session_no_leak(self):
        oc.storeOperation("t1", "s1", "op-1", "hashA", {"success": True})
        assert oc.checkOperation("t1", "s2", "computer_shell", "op-1", "hashA") is None

    def test_same_id_different_params_conflict(self):
        oc.storeOperation("t1", "sess", "op-1", "hashA", {"success": True})
        hit = oc.checkOperation("t1", "sess", "computer_shell", "op-1", "hashB")
        assert hit is not None and hit["conflict"] is True
        assert hit["result"].get("refusal_code") == "operation_conflict"

    def test_ttl_expiry_reexecutes(self):
        oc.storeOperation("t1", "sess", "op-1", "hashA", {"success": True})
        oc._setClockForTest(lambda: float(oc.TTL_SECONDS + 1))
        assert oc.checkOperation("t1", "sess", "computer_shell", "op-1", "hashA") is None

    def test_lru_eviction_bounded(self):
        for i in range(oc.MAX_ENTRIES + 10):
            oc.storeOperation("t1", "sess", f"op-{i}", "hashA", {"n": i})
        assert oc.checkOperation("t1", "sess", "computer_shell", "op-0", "hashA") is None  # 最旧被逐
        assert oc.checkOperation("t1", "sess", "computer_shell", f"op-{oc.MAX_ENTRIES + 9}", "hashA") is not None

    def test_invalid_operation_id_rejected(self):
        """operation_id 形状守卫：非安全字符拒绝（防注入到键/日志）。"""
        with pytest.raises(oc.OperationCacheError):
            oc.storeOperation("t1", "sess", "坏 id 空格", "hashA", {})


class TestExecutorIntegration:
    """真 Agent 执行器接入（装置照 liveLlmThreeTurnProbe 先例）。"""

    @pytest.fixture(scope="class")
    def executor(self):
        """真 Agent 装置（liveLlmThreeTurnProbe 先例）。

        环境变量用 patch.dict 作用域化——guardrail off 是进程级全局面
        （lane_mutex.hold 在 guardrail 关闭时直通互斥），裸改 os.environ 会
        泄漏给同进程后续测试（test_handler_holds_desktop_lane 的占道即被
        直通穿透），必须随 fixture 退出恢复。
        """
        import os
        from unittest.mock import patch

        from tests.manual._liveVerifyIsolation import isolatedDataRoot

        root = isolatedDataRoot(prefix="nvopcache-")
        from neurova.agent_core import Agent, AgentConfig

        with patch.object(Agent, "_load_identity"), \
             patch.object(Agent, "_init_memory_modules"), \
             patch.object(Agent, "_init_cognitive_graph"):
            config = AgentConfig(
                agent_id="opcache_t", name="OpCacheT",
                workspace_path=os.path.join(root, "ws_opcache"),
                enable_memory=False, enable_tts=False, enable_asr=False,
                enable_evolution=False, enable_experience_summary=False,
                enable_cognitive_capabilities=False,
            )
            agent = Agent(config=config)
        env_patch = patch.dict(os.environ, {"NEUROVA_CUA_GUARDRAIL": "off"})
        env_patch.start()
        yield agent.tool_executor
        env_patch.stop()

    def test_same_operation_id_executes_once(self, executor):
        import asyncio

        from neurova.core.turn_context import set_turn_tool_call_id

        oc.resetForTest()

        async def scenario():
            set_turn_tool_call_id("opcache-1")
            first = await executor.execute(
                "computer_shell", {"command": "echo ocprobe", "operation_id": "op-x1"})
            set_turn_tool_call_id("opcache-2")
            second = await executor.execute(
                "computer_shell", {"command": "echo ocprobe", "operation_id": "op-x1"})
            set_turn_tool_call_id("opcache-3")
            third = await executor.execute(
                "computer_shell", {"command": "echo ocprobe", "operation_id": "op-x2"})
            set_turn_tool_call_id(None)
            return first, second, third

        first, second, third = asyncio.run(scenario())
        assert first.get("success") is True, first
        assert second.get("cached") is True, second
        assert second.get("stdout") == first.get("stdout"), second
        assert third.get("cached") is None or third.get("cached") is False, third
        assert third.get("success") is True, third
        # "只跑一次"的机制证明：cached=True 只能由 preflight 短路产出
        # （管道中无第二处赋值），second 走的就是"未真实执行"路径
        assert first.get("stdout").strip() == "ocprobe"

    def test_no_operation_id_unchanged(self, executor):
        import asyncio

        from neurova.core.turn_context import set_turn_tool_call_id

        async def scenario():
            set_turn_tool_call_id("opcache-4")
            out = await executor.execute("computer_shell", {"command": "echo nocache"})
            set_turn_tool_call_id(None)
            return out

        out = asyncio.run(scenario())
        assert out.get("success") is True, out
        assert "cached" not in out, out
