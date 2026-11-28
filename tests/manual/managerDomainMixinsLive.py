# -*- coding: utf-8 -*-
"""MemoryManager 三组领域 mixin 的真实链路活验。

覆盖 emotion、cognition、graph 三组：真 app lifespan、真 JWT、真 HTTP 写读，
以及关系图端到端遍历；同时核对迁移方法的运行时归属、启动 ERROR 计数和
仓内真实数据目录内容指纹。

跑法（仓库根）：

    PYTHONPATH="$(git rev-parse --show-toplevel)" .venv/Scripts/python.exe -m tests.manual.managerDomainMixinsLive
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parents[2]
USER_ID = "manager-mixin-live-user"
CONTENT_ONE = "MemoryManager 领域拆分活验：今天完成拆分，非常开心"
CONTENT_TWO = "MemoryManager 领域拆分活验：关系图链路保持可用"
SEARCH_TERM = "领域拆分活验"

failures: list[str] = []
readings: dict = {}


class ErrorCollector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dataFingerprints() -> dict[str, str]:
    shots: dict[str, str] = {}
    for root in (REPO / "data", REPO / "agent_workspaces"):
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                shots[str(path.relative_to(REPO))] = _md5(path)
    return shots


def _request(client, method: str, path: str, *, headers: dict, **kwargs) -> dict:
    response = client.request(method, path, headers=headers, **kwargs)
    readings[path] = {"status": response.status_code}
    if response.status_code >= 300:
        failures.append("%s %s 返回 %s：%s" % (
            method, path, response.status_code, response.text[:240],
        ))
        return {}
    try:
        payload = response.json()
    except ValueError:
        failures.append("%s %s 返回的不是 JSON" % (method, path))
        return {}
    if payload.get("code") != 0:
        failures.append("%s %s 业务码非 0：%s" % (method, path, payload))
    return payload.get("data") or {}


def main() -> int:
    before = _dataFingerprints()
    from tests.manual._liveVerifyIsolation import isolatedAgentWorkspaces, isolatedDataRoot

    dataRoot = isolatedDataRoot(prefix="neurovaManagerDomainMixins")
    workspaceRoot = isolatedAgentWorkspaces(prefix="neurovaManagerDomainMixins")
    readings["isolated_data_root"] = str(dataRoot)
    readings["isolated_workspace_root"] = str(workspaceRoot)

    collector = ErrorCollector()
    rootLogger = logging.getLogger()
    rootLogger.addHandler(collector)
    try:
        from fastapi.testclient import TestClient

        from neurova.api.app import create_app, get_app_state
        from neurova.api.auth import create_access_token

        with TestClient(create_app()) as client:
            token = create_access_token({
                "sub": USER_ID,
                "user_id": USER_ID,
                "username": USER_ID,
                "neuser_id": USER_ID,
                "role": "user",
            })
            headers = {"Authorization": "Bearer " + token}
            state = get_app_state()
            agent = state.get_agent("default") if state else None
            manager = getattr(agent, "memory_manager", None)
            if manager is None:
                failures.append("真 lifespan 未提供 default agent 的 memory_manager")
                return _report(before, collector)

            ownerChecks = {
                "analyze_emotion": "neurova.cognitive_layers.memory_layer.manager_emotion",
                "get_self_model": "neurova.cognitive_layers.memory_layer.manager_cognition",
                "add_relation": "neurova.cognitive_layers.memory_layer.manager_graph",
            }
            readings["method_owners"] = {
                name: getattr(type(manager), name).__module__ for name in ownerChecks
            }
            for name, expected in ownerChecks.items():
                if getattr(type(manager), name).__module__ != expected:
                    failures.append("运行时方法归属漂移：%s 应属于 %s" % (name, expected))

            first = _request(
                client, "POST", "/api/v1/memory", headers=headers,
                json={"content": CONTENT_ONE, "auto_classify": False},
            )
            second = _request(
                client, "POST", "/api/v1/memory", headers=headers,
                json={"content": CONTENT_TWO, "auto_classify": False},
            )
            firstId = first.get("memory_id")
            secondId = second.get("memory_id")
            readings["memory_ids"] = [firstId, secondId]
            if not firstId or not secondId:
                failures.append("两条真端点写入未同时交出 memory_id")

            found = _request(
                client, "GET", "/api/v1/memory", headers=headers,
                params={"query": SEARCH_TERM, "limit": 20},
            )
            readings["search_count"] = found.get("count", -1)
            if found.get("count", 0) < 2:
                failures.append("HTTP 写入后按共同子串召回不足两条")

            emotion = _request(
                client, "POST", "/api/v1/memory/emotion/analyze", headers=headers,
                json={"text": "今天完成拆分，非常开心"},
            )
            readings["emotion_keys"] = sorted(emotion)
            readings["emotion_score"] = emotion.get("score")
            readings["emotion_tags"] = emotion.get("tags")
            if emotion.get("score", 0.0) <= 0.0 or not emotion.get("tags"):
                failures.append("情感分析端点未返回非零 score 与非空 tags")
            timeline = _request(
                client, "GET", "/api/v1/memory/emotion/timeline", headers=headers,
                params={"range": "7d"},
            )
            readings["timeline_range"] = timeline.get("range")
            readings["timeline_points"] = len(timeline.get("points") or [])
            timelineEvents = [
                point for point in (timeline.get("points") or []) if point.get("count", 0) > 0
            ]
            readings["timeline_event_points"] = timelineEvents
            if readings["timeline_range"] != "7d" or readings["timeline_points"] != 7:
                failures.append("情感时间线端点未返回 7 个 7d 分桶")
            if len(timelineEvents) != 1 or timelineEvents[0].get("valence", 0.0) <= 0.0:
                failures.append("情感时间线没有读到唯一正向情绪事件")
            elif "非常开心" not in (timelineEvents[0].get("excerpt") or ""):
                failures.append("情感时间线峰值摘要没有指向本轮写入的记忆")

            _request(
                client, "PUT", "/api/v1/memory/self-model", headers=headers,
                json={"capabilities": ["memory_mixin_live_probe"]},
            )
            profile = _request(
                client, "GET", "/api/v1/memory/self-model", headers=headers,
            )
            capabilityConfidence = manager._ensure_self_model_module().get_capability_confidence(
                "memory_mixin_live_probe"
            )
            readings["self_model"] = profile
            readings["probe_capability_confidence"] = capabilityConfidence
            if profile.get("capabilities_count", 0) < 1 or capabilityConfidence != 0.8:
                failures.append("自我模型写入后读不到本轮声明能力及其 0.8 置信度")

            if firstId and secondId:
                with manager.request_scope(USER_ID, USER_ID):
                    readings["relation_added"] = manager.add_relation(
                        source_id=firstId,
                        target_id=secondId,
                        relation_type="association",
                        strength=0.9,
                    )
                    readings["relation_count"] = len(manager.get_relations(memory_id=firstId))
                if not readings["relation_added"] or readings["relation_count"] < 1:
                    failures.append("真实关系写入未落到 RelationModule")
                traversal = _request(
                    client, "GET", "/api/v1/memory/relations/%s/traverse" % firstId,
                    headers=headers,
                    params={"method": "bfs", "max_depth": 2},
                )
                readings["traversal"] = {
                    "path_count": traversal.get("path_count", -1),
                    "node_ids": sorted(node.get("id") for node in (traversal.get("nodes") or [])),
                    "edges": traversal.get("edges") or [],
                }
                expectedNodeIds = sorted([firstId, secondId])
                expectedEdges = [{
                    "source": firstId,
                    "target": secondId,
                    "type": "association",
                    "strength": 0.9,
                }]
                if (
                    traversal.get("path_count", 0) < 1
                    or readings["traversal"]["node_ids"] != expectedNodeIds
                    or readings["traversal"]["edges"] != expectedEdges
                ):
                    failures.append("关系图 HTTP 遍历没有读到本轮写入的精确节点与边")
    finally:
        rootLogger.removeHandler(collector)

    readings["startup_and_request_errors"] = collector.messages
    if collector.messages:
        failures.append("真实链路产生 %d 条 ERROR 日志" % len(collector.messages))
    return _report(before, collector)


def _report(before: dict[str, str], collector: ErrorCollector) -> int:
    after = _dataFingerprints()
    changed = sorted(
        key for key in set(before) | set(after) if before.get(key) != after.get(key)
    )
    readings["repo_data_touched"] = changed
    if changed:
        failures.append("仓内真实数据目录被本轮改写：%s" % changed)
    print(json.dumps(readings, ensure_ascii=False, indent=2))
    for failure in failures:
        print("[FAIL] " + failure)
    if failures:
        return 1
    print("LIVE-PASS：三组 mixin 运行时归属正确，真 HTTP 写读/情感/认知/关系图通过，ERROR=0，真实数据目录未动")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
