"""渠道会话刚写完就打开时，不能全库扫描或把其他 Agent 的历史当作本轮。"""
import asyncio
import json
import threading
import time
from pathlib import Path

import pytest

from neurova.api.endpoints import console, console_reads
from neurova.session_manager import SessionManager


@pytest.fixture
def repo(tmp_path, monkeypatch):
    sessions = SessionManager(sessions_dir=str(tmp_path), singleton=False)
    monkeypatch.setattr(console, "get_session_repository", lambda: sessions)
    monkeypatch.setattr(console, "_get_user_id", lambda *args: "owner")
    return sessions


def seedSessions(root, count):
    folder = root / "robot"
    folder.mkdir(exist_ok=True)
    for i in range(count):
        sid = f"local_{i:04}"
        (folder / f"session_{sid}_2026-09-01.json").write_text(json.dumps({
            "agent_id": "robot", "session_id": sid, "user_id": "owner",
            "messages": [{"role": "user", "content": "x" * 512}],
            "created_at": "2026-09-01", "total_messages": 1,
        }), encoding="utf-8")


def testChannelWriteKeepsListIndexHot(tmp_path, repo, monkeypatch):
    seedSessions(tmp_path, 160)
    repo.list_sessions("robot", "owner")
    sid = "robot:group:sender"
    repo.save_message("robot", sid, "user", "正文", {"source_channel": "feishu"}, user_id="owner")
    reads = []
    read = repo._read_session_file

    def counted(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(repo, "_read_session_file", counted)
    for part in ("user", "assistant"):
        if part == "assistant":
            repo.save_message("robot", sid, part, "答复", user_id="owner")
            reads.clear()
        start = time.perf_counter()
        rows = repo.list_sessions("robot", "owner")
        print(f"channel list after {part}: {1000*(time.perf_counter()-start):.1f} ms, reads={len(reads)}")
        assert [row["source_channel"] for row in rows if row["id"] == sid] == ["feishu"]
        assert reads == []


def testColdIndexEnumeratesDirectoryConstantTimes(tmp_path, repo, monkeypatch):
    seedSessions(tmp_path, 160)
    scans = []
    glob = Path.glob

    def counted(path, pattern, **options):
        if path == tmp_path / "robot":
            scans.append(pattern)
        return glob(path, pattern, **options)

    monkeypatch.setattr(Path, "glob", counted)
    start = time.perf_counter()
    assert len(repo.list_sessions("robot", "owner")) == 160
    print(f"cold list: {1000*(time.perf_counter()-start):.1f} ms, scans={len(scans)}")
    assert len(scans) <= 3


@pytest.mark.asyncio
async def testHistoryUsesAuthorizedAgentAndDoesNotBlockLoop(tmp_path, repo, monkeypatch):
    seedSessions(tmp_path, 160)
    sid = "robot:group:sender"
    repo.save_message("robot", sid, "user", "来信", user_id="owner")
    calls = []
    onLoop = []
    mainThread = threading.get_ident()
    for name in ("get_history", "find_session", "readTimelinePage", "list_sessions"):
        def instrument(method, original):
            def observe(*args, **kwargs):
                calls.append(method)
                if threading.get_ident() == mainThread:
                    onLoop.append(method)
                return original(*args, **kwargs)
            return observe
        monkeypatch.setattr(repo, name, instrument(name, getattr(repo, name)))
    start = time.perf_counter()
    result = await console_reads.getHistory(sid, None, {})
    print(f"history: {1000*(time.perf_counter()-start):.1f} ms, calls={calls}")
    assert [row["content"] for row in result["data"]["messages"]] == ["来信"]
    assert calls == ["find_session", "get_history"]
    await asyncio.gather(console_reads.getTimeline(sid, None, 0, 0, {}),
                         console_reads.listSessions("robot", None, {}))
    assert not onLoop


def testSessionPrefixCannotPullSiblingHistory(repo):
    repo.save_message("robot", "group", "user", "一", user_id="owner")
    repo.save_message("robot", "group_other", "user", "二", user_id="other")
    assert [m["content"] for m in repo.get_history("robot", "group")] == ["一"]
