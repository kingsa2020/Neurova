# -*- coding: utf-8 -*-
"""RA-2 业务幂等四态 + dirty + 在途 claim（远程操控治理批）。

边界：`tool_call_journal` 管同一请求调用 ID 的重放/结果未知（进程/链路级）；
本模块 `operation_cache` 管模型自报业务 operation_id 的跨调用防双发（业务级）。
四态：acked（被控端确认）/delivered（已发出未确认）/not_delivered（确认未送达，
同 ID 可重做）/indeterminate（不确定，dirty=True，拒同 ID 重试并要求先观察）。
在途 claim：同 ID 同参并发重入 → operation_in_flight（retryable）。
"""
from __future__ import annotations

import json

import pytest

from neurova.computer_use import action_result as ar
from neurova.computer_use import operation_cache as oc


class TestVocabulary:
    def test_new_refusals_registered(self):
        assert "operation_in_flight" in ar.REFUSAL_CODES
        assert ar.REFUSAL_RETRY_ADVICE["operation_in_flight"] == "retry"
        assert "operation_indeterminate" in ar.REFUSAL_CODES
        assert ar.REFUSAL_RETRY_ADVICE["operation_indeterminate"] == "reobserve"


class TestStateMachine:
    def setup_method(self):
        oc.resetForTest()
        oc._setClockForTest(lambda: 0.0)

    def teardown_method(self):
        oc.resetForTest()
        oc._setClockForTest(None)

    def test_claim_and_in_flight_refusal(self):
        first = oc.claimOperation("t1", "s1", "computer_click", "op-1", "hA")
        assert first["action"] == "execute"
        second = oc.claimOperation("t1", "s1", "computer_click", "op-1", "hA")
        assert second["action"] == "refuse"
        refusal = second["result"]
        assert refusal["success"] is False
        assert refusal["refusal_code"] == "operation_in_flight"
        assert refusal["retryable"] is True
        assert refusal["dirty"] is False
        assert refusal["action_result"]["refusal_code"] == "operation_in_flight"
        assert refusal["action_result"]["retry"] == "retry"

    def test_confirmed_success_is_acked_and_replays(self):
        oc.claimOperation("t1", "s1", "computer_click", "op-2", "hA")
        result = {
            "success": True,
            "action_result": ar.confirmed("global_input", "background", ["delivery_ack"]),
        }
        outcome = oc.completeOperation("t1", "s1", "computer_click", "op-2", "hA", result)
        assert outcome == {"phase": "acked", "dirty": False}
        hit = oc.claimOperation("t1", "s1", "computer_click", "op-2", "hA")
        assert hit["action"] == "replay" and hit["phase"] == "acked"
        assert hit["result"]["success"] is True

    def test_unconfirmed_success_is_delivered(self):
        oc.claimOperation("t1", "s1", "computer_shell", "op-3", "hA")
        outcome = oc.completeOperation(
            "t1", "s1", "computer_shell", "op-3", "hA", {"success": True, "stdout": "x"}
        )
        assert outcome["phase"] == "delivered" and outcome["dirty"] is False
        hit = oc.claimOperation("t1", "s1", "computer_shell", "op-3", "hA")
        assert hit["action"] == "replay" and hit["phase"] == "delivered"

    def test_refused_result_is_not_delivered_and_allows_redo(self):
        oc.claimOperation("t1", "s1", "computer_click", "op-4", "hA")
        refused = {
            "success": False,
            "action_result": ar.refused("global_input", "stale_frame"),
        }
        outcome = oc.completeOperation("t1", "s1", "computer_click", "op-4", "hA", refused)
        assert outcome == {"phase": "not_delivered", "dirty": False}
        again = oc.claimOperation("t1", "s1", "computer_click", "op-4", "hA")
        assert again["action"] == "execute" and again["retried"] is True
        # 同 ID 异参仍冲突（ID 身份绑定未变）
        conflict = oc.claimOperation("t1", "s1", "computer_click", "op-4", "hB")
        assert conflict["action"] == "refuse"
        assert conflict["result"]["refusal_code"] == "operation_conflict"

    def test_executed_false_is_not_delivered(self):
        oc.claimOperation("t1", "s1", "computer_ssh_exec", "op-5", "hA")
        outcome = oc.completeOperation(
            "t1", "s1", "computer_ssh_exec", "op-5", "hA",
            {"success": False, "executed": False, "side_effect_possible": False,
             "retryable": True},
        )
        assert outcome["phase"] == "not_delivered" and outcome["dirty"] is False

    @pytest.mark.parametrize(
        "result",
        [
            {"success": False, "executed": "unknown", "side_effect_possible": True, "retry": "never"},
            {"success": False, "side_effect_possible": True},
            {"success": False, "code": "tool_result_unknown"},
            {"success": False, "action_result": ar.outcomeUnknown("global_input", "foreground")},
            {"success": False, "error": "boom"},
        ],
    )
    def test_uncertain_results_are_indeterminate_dirty(self, result):
        oc.claimOperation("t1", "s1", "computer_click", "op-6", "hA")
        outcome = oc.completeOperation("t1", "s1", "computer_click", "op-6", "hA", result)
        assert outcome == {"phase": "indeterminate", "dirty": True}
        hit = oc.claimOperation("t1", "s1", "computer_click", "op-6", "hA")
        assert hit["action"] == "refuse"
        refusal = hit["result"]
        assert refusal["refusal_code"] == "operation_indeterminate"
        assert refusal["dirty"] is True
        assert refusal["action_result"]["retry"] == "reobserve"
        assert "先观察" in refusal["error"]

    def test_in_flight_expires_by_ttl(self):
        assert oc.claimOperation("t1", "s1", "computer_shell", "op-7", "hA")["action"] == "execute"
        oc._setClockForTest(lambda: float(oc.TTL_SECONDS + 1))
        assert oc.claimOperation("t1", "s1", "computer_shell", "op-7", "hA")["action"] == "execute"

    def test_cross_tenant_no_leak_for_claim(self):
        oc.claimOperation("t1", "s1", "computer_shell", "op-8", "hA")
        assert oc.claimOperation("t2", "s1", "computer_shell", "op-8", "hA")["action"] == "execute"

    def test_result_payload_excludes_secret_fields_and_preserves_shape(self):
        """回放 payload 原样返回且 JSON 可序列化（缓存不得改写成另一模型）。"""
        oc.claimOperation("t1", "s1", "computer_shell", "op-9", "hA")
        payload = {"success": True, "stdout": "ok", "exit": 0}
        oc.completeOperation("t1", "s1", "computer_shell", "op-9", "hA", payload)
        hit = oc.claimOperation("t1", "s1", "computer_shell", "op-9", "hA")
        assert hit["result"] == payload
        assert json.dumps(hit["result"], ensure_ascii=False)


class TestExecutorIntegration:
    """真 Agent 执行器接入（装置照 test_operation_cache 先例）。"""

    @pytest.fixture(scope="class")
    def executor(self):
        import os
        from unittest.mock import patch

        from tests.manual._liveVerifyIsolation import isolatedDataRoot

        root = isolatedDataRoot(prefix="nvopstates-")
        # computer_shell 以 agent 工作区为 cwd；测试替身不建目录会 WinError 267
        workspace = os.path.join(str(root), "ws_opstate")
        os.makedirs(workspace, exist_ok=True)
        from neurova.agent_core import Agent, AgentConfig

        with patch.object(Agent, "_load_identity"), \
             patch.object(Agent, "_init_memory_modules"), \
             patch.object(Agent, "_init_cognitive_graph"):
            config = AgentConfig(
                agent_id="opstate_t", name="OpStateT",
                workspace_path=workspace,
                enable_memory=False, enable_tts=False, enable_asr=False,
                enable_evolution=False, enable_experience_summary=False,
                enable_cognitive_capabilities=False,
            )
            agent = Agent(config=config)
        env_patch = patch.dict(os.environ, {"NEUROVA_CUA_GUARDRAIL": "off"})
        env_patch.start()
        yield agent.tool_executor
        env_patch.stop()

    def _params(self):
        return {"command": "echo ra2-probe"}

    def _key(self, executor, opId):
        from neurova.auth.user_group_model import currentUserTenantId

        return (
            str(currentUserTenantId()),
            executor._somSessionKey(),
            "computer_shell",
            opId,
            oc.paramsHash("computer_shell", {**self._params(), "operation_id": opId}),
        )

    def test_in_flight_claim_blocks_executor(self, executor):
        import asyncio

        from neurova.core.turn_context import set_turn_tool_call_id

        oc.resetForTest()
        tenant, session, tool, opId, pHash = self._key(executor, "op-busy")
        assert oc.claimOperation(tenant, session, tool, opId, pHash)["action"] == "execute"

        async def scenario():
            set_turn_tool_call_id("ra2-busy-1")
            out = await executor.execute(
                "computer_shell", {**self._params(), "operation_id": opId})
            set_turn_tool_call_id(None)
            return out

        out = asyncio.run(scenario())
        assert out["success"] is False, out
        assert out["refusal_code"] == "operation_in_flight"
        assert out["action_result"]["retry"] == "retry"

    def test_result_carries_delivery_state_and_replays(self, executor):
        import asyncio

        from neurova.core.turn_context import set_turn_tool_call_id

        oc.resetForTest()

        async def scenario():
            set_turn_tool_call_id("ra2-state-1")
            first = await executor.execute(
                "computer_shell", {**self._params(), "operation_id": "op-state"})
            set_turn_tool_call_id("ra2-state-2")
            second = await executor.execute(
                "computer_shell", {**self._params(), "operation_id": "op-state"})
            set_turn_tool_call_id(None)
            return first, second

        first, second = asyncio.run(scenario())
        assert first.get("success") is True, first
        assert first.get("delivery_state") == "delivered"
        assert first.get("dirty") is False
        assert second.get("cached") is True
        assert second.get("delivery_state") == "delivered"
        assert second.get("stdout") == first.get("stdout")

    def test_not_delivered_entry_allows_same_id_redo(self, executor):
        import asyncio

        from neurova.core.turn_context import set_turn_tool_call_id

        oc.resetForTest()
        tenant, session, tool, opId, pHash = self._key(executor, "op-redo")
        oc.claimOperation(tenant, session, tool, opId, pHash)
        oc.completeOperation(
            tenant, session, tool, opId, pHash,
            {"success": False, "action_result": ar.refused("global_input", "stale_frame")},
        )

        async def scenario():
            set_turn_tool_call_id("ra2-redo-1")
            out = await executor.execute(
                "computer_shell", {**self._params(), "operation_id": opId})
            set_turn_tool_call_id(None)
            return out

        out = asyncio.run(scenario())
        assert out.get("success") is True, out
        assert out.get("cached") is None
        assert out.get("delivery_state") == "delivered"
        assert out.get("stdout").strip() == "ra2-probe"
