# -*- coding: utf-8 -*-
"""工具结果载荷出口脱敏（P1）：结果正文同样不得原样进入观察面。

缺陷实形：`stream_sync_events.buildToolResultPayload` 把工具结果放到 `result`，
`chat_streaming` 的 SSE 转发把工具消息原样（`content`）送到 emitter；而
`privacy_gate.TOOL_PAYLOAD_KEYS` 只覆盖调用入参 `params`/`arguments`。
结果里的口令、密钥、Bearer 令牌因此原样进入 Web 实时观察面/SSE。

与入参不同，结果正文允许是**任意纯文本**（`ok`、`产出文本`）：脱敏必须
原地打码敏感片段，不得整段丢弃或改形态。
"""

import json
from pathlib import Path

from neurova.agent.stream_sync_events import buildToolResultPayload
from neurova.security import privacy_gate
from neurova.security.privacy_gate import redact_tool_messages_for_channel

SECRET = "hunter2"
SK = "sk-abcdefghijklmnop"
BEARER_TOKEN = "Bearer abcdef123456"


def _resultKeys():
    keys = getattr(privacy_gate, "TOOL_RESULT_KEYS", None)
    assert keys is not None, "隐私门没有声明工具结果载荷键契约（TOOL_RESULT_KEYS）"
    return tuple(keys)


def test_result_json_string_secrets_redacted():
    msg = {
        "type": "tool_result",
        "tool_name": "vault_read",
        "result": json.dumps({"ok": True, "password": SECRET, "api_key": SK}),
    }
    out = redact_tool_messages_for_channel([msg])[0]
    blob = json.dumps(out, ensure_ascii=False)
    assert SECRET not in blob and SK not in blob, f"结果字段敏感值原样出口：{blob}"
    assert "ok" in str(out["result"]), "脱敏不得丢掉非敏感结果内容"


def test_result_plain_text_secrets_redacted_without_dropping_text():
    text = f"stdout: password={SECRET}\nAuthorization: {BEARER_TOKEN}\nsecret=TopSecretValue9"
    out = redact_tool_messages_for_channel([{"type": "tool_result", "result": text}])[0]
    blob = json.dumps(out, ensure_ascii=False)
    assert SECRET not in blob, f"结果纯文本口令原样出口：{blob}"
    assert "abcdef123456" not in blob, f"结果纯文本 Bearer 原样出口：{blob}"
    assert "TopSecretValue9" not in blob, f"结果纯文本密钥原样出口：{blob}"
    assert out["result"], "纯文本结果不得整段被丢弃"
    assert "stdout:" in out["result"]


def test_tool_message_content_secrets_redacted():
    msg = {
        "role": "tool",
        "tool_call_id": "c1",
        "name": "vault_read",
        "content": json.dumps({"ok": True, "token": "abcdef123456"}),
    }
    out = redact_tool_messages_for_channel([msg])[0]
    blob = json.dumps(out, ensure_ascii=False)
    assert "abcdef123456" not in blob, f"工具消息 content 原样出口：{blob}"
    assert "ok" in str(out["content"])


def test_plain_results_preserved():
    for text in ("ok", "产出文本"):
        out = redact_tool_messages_for_channel([
            {"type": "tool_result", "result": text},
            {"role": "tool", "content": text},
        ])
        assert out[0]["result"] == text, f"非敏感结果被改写：{out[0]}"
        assert out[1]["content"] == text, f"非敏感 content 被改写：{out[1]}"


def test_build_tool_result_payload_redacts_result():
    payload = buildToolResultPayload({
        "role": "tool",
        "tool_call_id": "c1",
        "name": "vault_read",
        "content": json.dumps({"ok": True, "password": SECRET, "api_key": SK}),
    })
    assert payload is not None
    blob = json.dumps(payload, ensure_ascii=False)
    assert SECRET not in blob and SK not in blob, f"流式工具结果投影泄露敏感值：{blob}"
    assert payload["name"] == "vault_read"
    assert "ok" in payload["result"]


def test_private_visibility_drops_result_keys():
    out = redact_tool_messages_for_channel([
        {"type": "tool_result", "result": "secret-result", "content": "secret-content", "visibility": "private"}
    ])[0]
    for key in _resultKeys():
        assert key not in out, f"visibility=private 仍透出结果载荷键 {key}：{out}"


def test_result_key_contract_covers_writer():
    keys = _resultKeys()
    assert set(keys) >= {"result", "content"}, f"结果键集合未覆盖写入端：{keys}"
    source = (
        Path(__file__).resolve().parents[3] / "neurova" / "agent" / "loops" / "base.py"
    ).read_text(encoding="utf-8")
    for key in keys:
        assert f'"{key}"' in source, f"结果键 {key} 在生产记录里不存在 —— 键集合已与写入端漂移"