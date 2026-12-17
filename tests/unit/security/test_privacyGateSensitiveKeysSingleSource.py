# -*- coding: utf-8 -*-
"""工具事件出口脱敏：敏感键集与 emit_masking 单一事实源（审计 C8 / F-08）。

缺陷实形：privacy_gate 自建正则漏 key_text/passphrase/private_key/access_token，
同一份「敏感键」在 emit_masking.SENSITIVE_PARAM_KEYS 已有定义。出口按自己的
正则脱敏，口令文本/私钥文本原样进入 channel/SSE。
"""

import json

from neurova.security import emit_masking, privacy_gate


def _payload():
    return {
        "key_text": "PRIVATE-KEY-TEXT",
        "passphrase": "PASSPHRASE-VALUE",
        "private_key": "PRIVATE-KEY-VALUE",
        "access_token": "ACCESS-TOKEN-VALUE",
        "db_password": "DB-PASSWORD-VALUE",
        "note": "normal",
    }


def test_sensitive_key_set_is_single_sourced():
    assert privacy_gate.SENSITIVE_PARAM_KEYS is emit_masking.SENSITIVE_PARAM_KEYS, (
        "privacy_gate 另建了一份敏感键集——必须复用 emit_masking.SENSITIVE_PARAM_KEYS"
    )


def test_all_emit_masking_keys_are_redacted_in_tool_events():
    out = privacy_gate.redact_tool_messages_for_channel(
        [{"type": "tool_call", "params": _payload(), "arguments": json.dumps(_payload())}]
    )[0]
    blob = json.dumps(out, ensure_ascii=False)
    for secret in (
        "PRIVATE-KEY-TEXT",
        "PASSPHRASE-VALUE",
        "PRIVATE-KEY-VALUE",
        "ACCESS-TOKEN-VALUE",
        "DB-PASSWORD-VALUE",
    ):
        assert secret not in blob, f"敏感键值原样出口：{secret}"
    assert out["params"]["note"] == "normal"


def test_key_driven_mask_helper_uses_the_same_set():
    assert privacy_gate.redactSensitiveValueByKey("key_text", "PRIVATE") != "PRIVATE"
    assert privacy_gate.redactSensitiveValueByKey("passphrase", "SECRET") != "SECRET"
    assert privacy_gate.redactSensitiveValueByKey("private_key", "KEY") != "KEY"
    assert privacy_gate.redactSensitiveValueByKey("note", "normal") == "normal"