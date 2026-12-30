"""真实后端对话闭环集成测试（live，默认跳过）。

前置：先启动真实后端（默认 http://localhost:9527，可用 NEUROVA_LIVE_BASE_URL 覆盖）。
本模块打 `integration_live` marker，由 tests/conftest.py 默认跳过；设置
`NEUROVA_RUN_LIVE_TESTS=1` 才执行——避免宿主机是否恰好有后端左右回归信号。
鉴权开启时设 `NEUROVA_LIVE_TOKEN`（Bearer token）。
所有用例带真实断言且不返回值；非 200/空回复直接失败，不打印 WARN 后静默放行。
"""
import json
import os
import sys
import time

import pytest
import requests

pytestmark = pytest.mark.integration_live

BASE_URL = os.environ.get("NEUROVA_LIVE_BASE_URL", "http://localhost:9527").rstrip("/")
AGENT_ID = os.environ.get("NEUROVA_LIVE_AGENT_ID", "agent_a").strip() or "agent_a"


def _authHeaders():
    token = os.environ.get("NEUROVA_LIVE_TOKEN", "").strip()
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _get_json(path, timeout=10, **kwargs):
    response = requests.get(
        f"{BASE_URL}{path}", timeout=timeout, headers=_authHeaders(), **kwargs
    )
    assert response.status_code == 200, (
        f"GET {path} 期望 200，实际 {response.status_code}: {response.text[:200]}"
    )
    return response.json()


def _health():
    response = requests.get(f"{BASE_URL}/health", timeout=5, headers=_authHeaders())
    assert response.status_code == 200, f"健康检查失败: {response.status_code}"
    payload = response.json()
    assert isinstance(payload, dict), f"/health 应返回对象，实际: {type(payload)}"
    assert payload.get("status") == "ok", f"/health status 异常: {payload}"
    assert payload.get("version"), f"/health 缺少 version: {payload}"
    return payload


def _agents():
    payload = _get_json("/api/v1/agents", timeout=10)
    assert isinstance(payload, list), f"/api/v1/agents 应返回数组，实际: {type(payload)}"
    return payload


def _chat(agent_id="", message="你好，请介绍一下你自己"):
    agent_id = agent_id or AGENT_ID
    body = {"agent_id": agent_id, "message": message}
    model = os.environ.get("NEUROVA_LIVE_MODEL", "").strip()
    if model:
        body["model"] = model
    start = time.time()
    response = requests.post(
        f"{BASE_URL}/api/v1/chat",
        json=body,
        headers=_authHeaders(),
        timeout=60,
    )
    elapsed = time.time() - start
    assert response.status_code == 200, (
        f"对话失败: {response.status_code} {response.text[:200]}"
    )
    payload = response.json()
    assert isinstance(payload, dict), f"/api/v1/chat 应返回对象: {type(payload)}"
    envelope = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    reply = envelope.get("reply")
    if not reply:
        reply = payload.get("reply", payload.get("text", payload.get("response", "")))
    assert isinstance(reply, str) and reply.strip(), f"对话回复为空: {payload}"
    return {"payload": payload, "reply": reply, "elapsed": elapsed}


def _memory_stats(agent_id=""):
    agent_id = agent_id or AGENT_ID
    payload = _get_json("/api/v1/memory/stats", timeout=10, params={"agent_id": agent_id})
    assert isinstance(payload, (dict, list)), f"记忆统计形状异常: {type(payload)}"
    return payload


def _evolution_stats(agent_id=""):
    agent_id = agent_id or AGENT_ID
    payload = _get_json(
        "/api/v1/runtime/evolution-queue/stats",
        timeout=10,
        params={"agent_id": agent_id},
    )
    assert isinstance(payload, (dict, list)), f"进化统计形状异常: {type(payload)}"
    return payload


def test_health():
    """检查服务健康"""
    payload = _health()
    assert payload["status"] == "ok"
    print(f"[OK] 服务健康: {payload.get('version')}")


def test_agent_list():
    """获取 Agent 列表"""
    agents = _agents()
    assert len(agents) > 0, "后端应至少返回一个 Agent"
    for item in agents:
        assert isinstance(item, dict) and item.get("agent_id"), f"Agent 条目形状异常: {item}"
    print(f"[OK] Agent 数量: {len(agents)}")


def test_chat():
    """发送对话消息并断言拿到非空回复"""
    result = _chat()
    reply = result["reply"]
    assert reply.strip(), "对话回复不能为空"
    print(f"[OK] 回复 ({result['elapsed']:.1f}s): {reply[:100]}...")


def test_memory_stats():
    """获取记忆统计"""
    stats = _memory_stats()
    assert stats is not None, "记忆统计不应为空"
    print(f"[OK] 记忆统计: {json.dumps(stats, ensure_ascii=False)[:200]}")


def test_evolution_stats():
    """获取进化统计"""
    stats = _evolution_stats()
    assert stats is not None, "进化统计不应为空"
    print(f"[OK] 进化统计: {json.dumps(stats, ensure_ascii=False)[:200]}")


def run_conversation_loop():
    """手动闭环脚本：真实后端就绪时可用 python 直接运行本文件。"""
    print("=" * 60)
    print("Neurova 知识-进化闭环 实际对话测试")
    print("=" * 60)

    _health()
    agents = _agents()
    assert agents, "后端应至少返回一个 Agent"

    rounds = [
        _chat(AGENT_ID, "我想学习Python编程，你能帮我吗？"),
        _chat(AGENT_ID, "帮我搜索一下Python最佳实践"),
        _chat(AGENT_ID, "刚才你推荐了什么？"),
    ]
    _memory_stats(AGENT_ID)
    _evolution_stats(AGENT_ID)

    success_count = sum(1 for item in rounds if item["reply"].strip())
    assert success_count >= 2, f"对话闭环仅 {success_count}/3 轮成功"
    print(f"[PASS] 闭环测试通过: {success_count}/3 轮成功")
    return rounds


if __name__ == "__main__":
    try:
        run_conversation_loop()
    except requests.exceptions.ConnectionError:
        print("[ERROR] 无法连接到后端服务，请先启动后端（项目 .venv 下 start.py --backend）")
        sys.exit(1)
    except Exception as e:
        print(f"[ERROR] 测试异常: {e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
