# -*- coding: utf-8 -*-
"""v3 分桶布局下的 agent 发现与会话定位（history 404 根因回归）。

生产布局（2026-11-24 拍板）：agent 根落在 `data/agent/<属主桶>/<agent_id>/`，
而 `discover_agent_ids()` 的文件系统发现只扫数据根一层（v2 平铺时代的口径）。
于是分桶后的 agent（如 `default`——恒登记但不在 agents.json 键里）两条都扫不到：

- 文件系统分支：`data/agent/share/default` 在二层，`data/` 顶层无 `default/`；
- 登记册分支：`agents.json` 只收显式登记，default 无键。

实测症状（2026-12-01）：渠道回合会话文件真实落在
`data/agent/share/default/sessions/session_auto-<hex>_<date>.json`，但
`GET /console/chat/history?session_id=auto-<hex>` 404——`find_session` 与
`list_sessions` 都经 `_all_session_dirs()`，而后者枚举不到该目录。
"""
import json

import pytest

import neurova.core.agent_workspaces as aw


@pytest.fixture()
def bucketed(tmp_path, monkeypatch):
    """生产同构布局：`data/agent/share/<id>/` + v2 平铺存量并存。"""
    monkeypatch.setenv("NEUROVA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv(aw.AGENT_WORKSPACES_ENV, raising=False)
    data = tmp_path / "data"
    share_default = data / "agent" / "share" / "default"
    (share_default / "sessions").mkdir(parents=True)
    (share_default / "agent_config.json").write_text("{}", encoding="utf-8")
    # 属主索引与生产同构（default → share 桶）；会话目录解析经它落回桶内
    aw.set_agent_owner("default", "")
    # conftest 的 autouse 隔离 fixture 注入 NEUROVA_SESSIONS_DIR（扁平覆盖），
    # 本组断言模拟生产形态（数据根分桶解析），删掉它 SessionManager
    # 才走 get_agent_sessions_dir 那条真路径。
    monkeypatch.delenv("NEUROVA_SESSIONS_DIR", raising=False)
    # v2 平铺存量（迁移前的老 agent）仍在场：发现必须两支都认
    flat = data / "legacy_agent"
    (flat / "sessions").mkdir(parents=True)
    (flat / "agent_config.json").write_text("{}", encoding="utf-8")
    return data


class TestDiscoveryFindsBucketedAgents:
    def test_bucketed_agent_is_discovered(self, bucketed):
        """红：`discover_agent_ids()` 只扫一层 → 分桶 agent 缺席。"""
        assert "default" in aw.discover_agent_ids()
        assert "legacy_agent" in aw.discover_agent_ids()

    def test_bucket_dir_itself_not_mistaken_as_agent(self, bucketed):
        """桶目录（share/）不是 agent 根，不得混进发现结果。"""
        assert "share" not in aw.discover_agent_ids()

    def test_sessions_dir_resolves_for_bucketed_agent(self, bucketed):
        """发现到的 agent，其会话目录解析必须落回桶内（读写同址）。"""
        assert aw.get_agent_sessions_dir("default") == (
            bucketed / "agent" / "share" / "default" / "sessions"
        )


class TestSessionReadPathSeesBucketedSessions:
    def _writeSessionFile(self, agentRoot, sessionId, userText):
        sessionsDir = agentRoot / "sessions"
        sessionsDir.mkdir(parents=True, exist_ok=True)
        payload = {
            "agent_id": "default",
            "session_id": sessionId,
            "session_date": "2026-12-01",
            "messages": [
                {"role": "user", "content": userText, "timestamp": "2026-12-01T00:00:00"},
            ],
            "created_at": "2026-12-01T00:00:00",
            "updated_at": "2026-12-01T00:00:00",
            "total_messages": 1,
            "title": "渠道回合",
            "user_id": "3",
        }
        (sessionsDir / f"session_{sessionId}_2026-12-01.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    def test_find_session_locates_session_under_bucket(self, bucketed, monkeypatch):
        """红：`find_session` 经 `_all_session_dirs()` 找不到桶内会话 → None。"""
        from neurova.session_manager import SessionManager

        SessionManager._instance = None
        self._writeSessionFile(
            bucketed / "agent" / "share" / "default", "auto-abc123def456", "hello"
        )
        repo = SessionManager()
        assert repo.find_session("auto-abc123def456") is not None

    def test_list_sessions_includes_bucketed_session(self, bucketed, monkeypatch):
        """红：`list_sessions()` 侧栏因此永远缺这条会话。"""
        from neurova.session_manager import SessionManager

        SessionManager._instance = None
        self._writeSessionFile(
            bucketed / "agent" / "share" / "default", "auto-abc123def456", "hello"
        )
        repo = SessionManager()
        listed = repo.list_sessions()
        assert any(s.get("session_id") == "auto-abc123def456" for s in listed)