# -*- coding: utf-8 -*-
"""A1（reference_ag 加固批）：`executed="unknown"` 的副作用语义升结构化字段。

验收（计划 docs/04-plans/2026-11-30-reference-ag-remote-tool-hardening-plan.md §2 A1）：
- `_sshNotExecutedEnvelope` 单源构造：executed="unknown"（已获部分输出后中断）
  恒携带 `side_effect_possible=True` 且 `retry="never"`——"不可盲目重试"从
  error 文本语义升为模型可直接读取的结构化字段；
- executed=False（确认未执行）携带 `side_effect_possible=False`，且既有
  retryable/holdAttempts 透传不受影响；
- 直连异常路径（_sshNotExecutedPayload）与漏斗信封路径共用同一构造器，
  一处改两路生效——两路投影逐键一致（词表封闭由构造器单源保证）。
"""

from neurova.tool_layers.computer_tools import ComputerToolsMixin


class TestUnknownSideEffectFlag:
    def test_unknown_carries_side_effect_flag_and_never(self):
        """红灯目标：unknown 载荷缺 side_effect_possible/retry 即失败。"""
        payload = ComputerToolsMixin._sshNotExecutedEnvelope(
            phase="exec",
            retryable=False,
            executed="unknown",
            error="已获部分输出后中断",
            host="h",
            command="c",
        )
        assert payload["executed"] == "unknown"
        assert payload["side_effect_possible"] is True
        assert payload["retry"] == "never"
        # unknown 语义下 retryable 恒 False（既有契约不变）
        assert payload["retryable"] is False

    def test_not_executed_marks_no_side_effect(self):
        """executed=False：确认未执行，side_effect_possible=False。"""
        payload = ComputerToolsMixin._sshNotExecutedEnvelope(
            phase="connect",
            retryable=True,
            executed=False,
            error="连接失败",
            host="h",
            command="c",
        )
        assert payload["executed"] is False
        assert payload["side_effect_possible"] is False
        assert payload["retryable"] is True
        # 确认未执行档不携带 retry 三值建议（可安全重试由 retryable 表达）
        assert "retry" not in payload

    def test_flag_absent_on_executed_false_payload_keys(self):
        """反向钉子：False 档不得误标 side_effect_possible=True。"""
        payload = ComputerToolsMixin._sshNotExecutedEnvelope(
            phase="timeout",
            retryable=True,
            executed=False,
            error="hold 窗口耗尽",
            host="h",
            command="c",
            holdAttempts=3,
            holdElapsedMs=1500,
        )
        assert payload["side_effect_possible"] is False
        assert payload["holdAttempts"] == 3
        assert payload["holdElapsedMs"] == 1500

    def test_direct_exception_path_same_projection(self):
        """直连异常路径（RemoteNotExecutedError）与漏斗路径投影逐键一致。"""
        from neurova.computer_use.ssh_runner import RemoteNotExecutedError

        rne = RemoteNotExecutedError("已获部分输出后中断", phase="exec",
                                     executed="unknown", retryable=False)
        via_exception = ComputerToolsMixin._sshNotExecutedPayload(
            rne, host="h", command="c")
        via_funnel = ComputerToolsMixin._sshNotExecutedEnvelope(
            phase="exec", retryable=False, executed="unknown",
            error="已获部分输出后中断", host="h", command="c")
        # 单源构造：两路除 error 叙述外逐键一致
        for key in ("error_code", "phase", "retryable", "executed", "host",
                    "command", "side_effect_possible"):
            assert via_exception[key] == via_funnel[key], key
        assert via_exception["side_effect_possible"] is True
