# -*- coding: utf-8 -*-
"""R4 显式本地录制（默认关；显式开启落盘/保留期/上限/审计/诚实失败）。

红灯锚点（实现前应失败）：
- `neurova.computer_use.realtime_recording` 尚不存在；
- `mediaPolicy()` 对 `NEUROVA_CU_REALTIME_RECORD=on` 仍报 `recording_supported=False`、
  `mode=memory_only`，且开启后帧/音频不落盘、无录制状态读面与审计摘要。
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest
from PIL import Image


def _jpeg(color=(20, 40, 60), size=(48, 32)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=70)
    return buf.getvalue()


def _envFor(tmp_path, monkeypatch, **extra):
    from neurova.computer_use import realtime_recording as rr

    for name in (
        rr.RECORD_ENV, rr.RECORD_DIR_ENV, rr.RECORD_RETENTION_ENV, rr.RECORD_MAX_ENV,
    ):
        monkeypatch.delenv(name, raising=False)
    for key, value in extra.items():
        monkeypatch.setenv(key, str(value))


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    from neurova.computer_use import desktop_pause, realtime_windows
    from neurova.core import cancel_token
    from neurova.security import desktop_audit

    for name in (
        "NEUROVA_CU_REALTIME_RECORD",
        "NEUROVA_CU_REALTIME_RECORD_DIR",
        "NEUROVA_CU_REALTIME_RECORD_RETENTION_HOURS",
        "NEUROVA_CU_REALTIME_RECORD_MAX_MB",
        "NEUROVA_CU_POLICY_JSON",
        "NEUROVA_CU_HIT_TEST",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(desktop_audit, "_DEFAULT_DB", str(tmp_path / "audit.db"))
    desktop_audit.reset_desktop_audit_store()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()
    yield
    desktop_audit.reset_desktop_audit_store()
    desktop_pause.resetForTest()
    cancel_token.resetTurnCancelToken()
    realtime_windows.resetRuntimesForTest()


def _auditRows(tool: str, session: str):
    from neurova.security import desktop_audit

    return desktop_audit.get_desktop_audit_store().query_actions(
        tool=tool, session=session, limit=200,
    )


class TestRecordingConfigAndPolicy:
    def testRecordingConfigDefaultsInvalidAndExplicitOn(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_recording as rr

        _envFor(tmp_path, monkeypatch)
        cfg = rr.recordingConfig(env={})
        assert cfg["enabled"] is False and cfg["requested"] is False
        assert cfg["source"] == "default"
        assert Path(cfg["path"]).name == "realtime_recordings"
        assert cfg["retention_hours"] == rr.DEFAULT_RETENTION_HOURS == 24.0
        assert cfg["max_bytes"] == rr.DEFAULT_MAX_BYTES == 64 * 1024 * 1024
        assert cfg["cleanup"] == "purge_expired_on_start_and_stop"
        assert set(cfg["format"]) >= {"frames", "audio"}
        assert cfg["invalid"] == []

        recordDir = tmp_path / "rec-cfg"
        env = {
            rr.RECORD_ENV: "on",
            rr.RECORD_DIR_ENV: str(recordDir),
            rr.RECORD_RETENTION_ENV: "2.5",
            rr.RECORD_MAX_ENV: "3",
        }
        cfg2 = rr.recordingConfig(env=env)
        assert cfg2["enabled"] is True and cfg2["requested"] is True
        assert cfg2["source"] == "env"
        assert cfg2["path"] == str(recordDir)
        assert cfg2["retention_hours"] == 2.5
        assert cfg2["max_bytes"] == 3 * 1024 * 1024
        assert cfg2["invalid"] == []

        bad = rr.recordingConfig(env={
            rr.RECORD_ENV: "maybe",
            rr.RECORD_RETENTION_ENV: "abc",
            rr.RECORD_MAX_ENV: "-1",
        })
        assert bad["enabled"] is False and bad["requested"] is False
        assert bad["source"] == "env_invalid"
        assert bad["requested_value"] == "maybe"
        assert set(bad["invalid"]) >= {"record", "retention_hours", "max_bytes"}
        assert bad["retention_hours"] == rr.DEFAULT_RETENTION_HOURS
        assert bad["max_bytes"] == rr.DEFAULT_MAX_BYTES

    def testMediaPolicyDefaultOffAndExplicitRecording(self, monkeypatch, tmp_path):
        from neurova.computer_use import realtime_session as rs

        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(tmp_path / "rec-policy"))
        policy = rs.mediaPolicy()
        assert policy["mode"] == "memory_only"
        assert policy["persist_frames"] is False and policy["persist_audio"] is False
        assert policy["retain_on_stop"] is False
        assert policy["recording_requested"] is False
        assert policy["recording_supported"] is True
        assert policy["recording"]["enabled"] is False
        assert policy["recording"]["path"] == str(tmp_path / "rec-policy")
        assert not (tmp_path / "rec-policy").exists()

        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        policy2 = rs.mediaPolicy()
        assert policy2["mode"] == "local_recording"
        assert policy2["persist_frames"] is True and policy2["persist_audio"] is True
        assert policy2["retain_on_stop"] is True
        assert policy2["recording_requested"] is True
        assert policy2["recording_supported"] is True
        assert policy2["recording"]["enabled"] is True
        assert policy2["recording"]["retention_hours"] == 24.0
        assert policy2["recording"]["max_bytes"] == 64 * 1024 * 1024


class TestExplicitRecordingWrites:
    def testDefaultOffWritesNothing(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_recording as rr
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-off"
        monkeypatch.setenv(rr.RECORD_DIR_ENV, str(recordDir))
        session = rs.RealtimeSession(SessionScope("t1", "s-off"))
        session.start()
        frame = rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=_jpeg(), monitor="0",
        )
        audio = rs.AudioChunk(
            seq=0, ts=0.0, sampleRate=16000, channels=1,
            format="pcm16", payload=b"\x00\x00" * 160,
        )
        out = session.pushVideoFrame(frame)
        ack = session.pushAudioChunk(audio)
        assert out["accepted"] is True and out["recorded"] is False
        assert ack["accepted"] is True and ack["recorded"] is False
        status = session.status()
        assert status["media_policy"]["mode"] == "memory_only"
        rec = status["recording"]
        assert rec["enabled"] is False and rec["active"] is False
        assert rec["frames_written"] == 0 and rec["audio_chunks_written"] == 0
        session.stop("done")
        assert not recordDir.exists()
        assert _auditRows("realtime_recording", "s-off") == []

    def testExplicitRecordingWritesFramesAudioManifestAndStatus(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-on"
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(recordDir))
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_RETENTION_HOURS", "12")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_MAX_MB", "2")

        secret = "SECRET-R4-RECORDING-TEXT-42"
        session = rs.RealtimeSession(SessionScope("t1", "s-rec"), owner="alice")
        status0 = session.start()
        assert status0["state"] == "active"
        rec0 = status0["media_policy"]["recording"]
        assert rec0["enabled"] is True and rec0["active"] is True
        assert status0["media_policy"]["mode"] == "local_recording"
        assert rec0["path"] == str(recordDir)
        assert rec0["retention_hours"] == 12.0
        assert rec0["max_bytes"] == 2 * 1024 * 1024
        sessionDir = Path(rec0["session_dir"])
        assert sessionDir.is_dir() and sessionDir.parent == recordDir
        assert (sessionDir / "manifest.json").is_file()

        frames = [_jpeg((i * 20, 30, 40), size=(48 + i, 32)) for i in range(3)]
        for index, payload in enumerate(frames):
            out = session.pushVideoFrame(rs.VideoFrame(
                seq=index, ts=index * 0.1, width=48 + index, height=32,
                mime="image/jpeg", payload=payload, monitor="0",
            ))
            assert out["accepted"] is True and out["recorded"] is True
        audioPayloads = [b"\x01\x00" * 160, b"\x02\x00" * 160]
        for index, payload in enumerate(audioPayloads):
            out = session.pushAudioChunk(rs.AudioChunk(
                seq=index, ts=index * 0.02, sampleRate=16000, channels=1,
                format="pcm16", payload=payload,
            ))
            assert out["accepted"] is True and out["recorded"] is True

        # 覆盖层注记与文字输入不得进入录制目录
        session.applyOverlay({"action": "note", "note": {"text": secret, "x": 1, "y": 2}})
        session.submitText(secret)

        status = session.status()
        rec = status["recording"]
        assert rec["active"] is True
        assert rec["frames_written"] == 3 and rec["audio_chunks_written"] == 2
        assert rec["bytes_written"] == sum(len(f) for f in frames) + sum(len(a) for a in audioPayloads)
        assert status["media_policy"]["recording"]["frames_written"] == 3

        frameIndex = [
            json.loads(line) for line in
            (sessionDir / "frames.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(frameIndex) == 3
        for index, entry in enumerate(frameIndex):
            assert entry["seq"] == index + 1
            assert entry["bytes"] == len(frames[index])
            assert len(entry["sha256"]) == 64
            assert entry["file"].startswith("frames/frame-")
            frameFile = sessionDir / entry["file"]
            assert frameFile.read_bytes() == frames[index]

        audioIndex = [
            json.loads(line) for line in
            (sessionDir / "audio.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(audioIndex) == 2
        assert audioIndex[0]["offset"] == 0
        assert audioIndex[1]["offset"] == len(audioPayloads[0])
        assert audioIndex[0]["sample_rate"] == 16000 and audioIndex[0]["channels"] == 1
        assert (sessionDir / "audio" / "audio.pcm").read_bytes() == b"".join(audioPayloads)

        manifest = json.loads((sessionDir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["tenant_id"] == "t1" and manifest["session_key"] == "s-rec"
        assert manifest["retention_hours"] == 12.0
        assert manifest["max_bytes"] == 2 * 1024 * 1024
        assert "api_key" not in json.dumps(manifest, ensure_ascii=False)
        assert secret not in json.dumps(manifest, ensure_ascii=False)

        for path in sessionDir.rglob("*"):
            if path.is_file():
                assert secret.encode("utf-8") not in path.read_bytes(), path
        session.stop("done")

    def testStopFinalizesManifestAndAuditsSummaryWithoutContent(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-audit"
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(recordDir))
        secret = "SECRET-R4-AUDIT-MEDIA-77"
        session = rs.RealtimeSession(SessionScope("t1", "s-audit"), owner="alice")
        session.start()
        frame = _jpeg()
        session.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=frame, monitor="0",
        ))
        session.pushAudioChunk(rs.AudioChunk(
            seq=0, ts=0.0, sampleRate=16000, channels=1,
            format="pcm16", payload=b"\x00\x00" * 80,
        ))
        session.submitText(secret)
        session.stop("test_stop")

        rec = session.status()["recording"]
        assert rec["active"] is False
        assert rec["stop_reason"] == "test_stop"
        assert rec["stopped_at"] and rec["stopped_at"] >= rec["started_at"]
        sessionDir = Path(rec["session_dir"])
        manifest = json.loads((sessionDir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["stop_reason"] == "test_stop"
        assert manifest["frames_written"] == 1 and manifest["audio_chunks_written"] == 1
        assert manifest["stopped_at"] >= manifest["started_at"]

        rows = _auditRows("realtime_recording", "s-audit")
        assert len(rows) == 2
        byAction = {json.loads(r["evidence"])["action"]: r for r in rows}
        assert set(byAction) == {"start", "stop"}
        for row in rows:
            assert row["user_id"] == "alice"
            assert row["effect"] == "unverifiable"
            evidence = json.loads(row["evidence"])
            assert evidence["mode"] == "local_recording"
            assert evidence["session_dir_name"] == sessionDir.name
            assert evidence["retention_hours"] == 24.0
            assert evidence["max_bytes"] == 64 * 1024 * 1024
            assert "format" in evidence
            dumped = json.dumps(row, ensure_ascii=False)
            assert secret not in dumped
            assert "base64" not in dumped
            assert frame.hex()[:64] not in dumped
        stopEvidence = json.loads(byAction["stop"]["evidence"])
        assert stopEvidence["frames_written"] == 1
        assert stopEvidence["audio_chunks_written"] == 1
        assert stopEvidence["bytes_written"] > 0
        assert stopEvidence["stop_reason"] == "test_stop"

    def testRecordingStartFailureHonestAndSessionContinues(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        blocker = tmp_path / "blocker-file"
        blocker.write_text("not a directory", encoding="utf-8")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(blocker))

        session = rs.RealtimeSession(SessionScope("t1", "s-fail"), owner="alice")
        status = session.start()
        assert status["state"] == "active"
        rec = status["recording"]
        assert rec["enabled"] is True and rec["active"] is False
        assert rec["error"].startswith("record_start_failed")
        assert rec["stop_reason"] == "start_failed"
        out = session.pushVideoFrame(rs.VideoFrame(
            seq=0, ts=0.0, width=48, height=32, mime="image/jpeg",
            payload=_jpeg(), monitor="0",
        ))
        assert out["accepted"] is True and out["recorded"] is False
        rows = _auditRows("realtime_recording", "s-fail")
        assert len(rows) == 1
        assert rows[0]["success"] == 0
        evidence = json.loads(rows[0]["evidence"])
        assert evidence["action"] == "start_failed"
        assert evidence["error"].startswith("record_start_failed")
        session.stop("done")

    def testRecordingSizeLimitStopsHonestly(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-limit"
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(recordDir))
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_MAX_MB", "0.0005")  # 524 bytes

        session = rs.RealtimeSession(SessionScope("t1", "s-limit"), owner="alice")
        session.start()
        payload = b"x" * 100
        recorded = []
        for index in range(7):
            out = session.pushVideoFrame(rs.VideoFrame(
                seq=index, ts=index * 0.1, width=10, height=10,
                mime="image/jpeg", payload=payload, monitor="0",
            ))
            assert out["accepted"] is True
            recorded.append(out["recorded"])
        assert recorded[:5] == [True] * 5
        assert recorded[5] is False and recorded[6] is False
        rec = session.status()["recording"]
        assert rec["active"] is False
        assert rec["limit_reached"] is True
        assert rec["stop_reason"] == "size_limit_exceeded"
        assert rec["bytes_written"] == 500
        assert rec["frames_written"] == 5
        rows = _auditRows("realtime_recording", "s-limit")
        actions = [json.loads(r["evidence"])["action"] for r in rows]
        assert actions.count("stop") == 1
        stopRow = [
            json.loads(r["evidence"]) for r in rows
            if json.loads(r["evidence"])["action"] == "stop"
        ][0]
        assert stopRow["stop_reason"] == "size_limit_exceeded"
        assert stopRow["limit_reached"] is True
        assert stopRow["bytes_written"] == 500
        session.stop("done")


class TestRecordingRetentionAndPaths:
    def testRecordingRetentionCleanupRemovesExpiredOnly(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_recording as rr
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-clean"
        recordDir.mkdir(parents=True)
        oldDir = recordDir / "t1_old_session"
        oldDir.mkdir()
        (oldDir / "manifest.json").write_text(json.dumps({
            "started_at": time.time() - 7200, "tenant_id": "t1", "session_key": "old",
        }), encoding="utf-8")
        (oldDir / "frames.jsonl").write_text("old\n", encoding="utf-8")
        freshDir = recordDir / "t1_fresh_session"
        freshDir.mkdir()
        (freshDir / "manifest.json").write_text(json.dumps({
            "started_at": time.time(), "tenant_id": "t1", "session_key": "fresh",
        }), encoding="utf-8")
        unrelated = recordDir / "not-a-recording"
        unrelated.mkdir()
        (unrelated / "keep.txt").write_text("keep", encoding="utf-8")

        result = rr.cleanupExpiredRecordings(recordDir, 1.0)
        assert result["removed"] == 1 and result["removed_dirs"] == [oldDir.name]
        assert not oldDir.exists() and freshDir.exists() and unrelated.exists()
        assert result["errors"] == []

        # 会话启动时自动清理过期目录，且结果进状态读面
        oldDir2 = recordDir / "t1_old2"
        oldDir2.mkdir()
        (oldDir2 / "manifest.json").write_text(json.dumps({
            "started_at": time.time() - 7200,
        }), encoding="utf-8")
        monkeypatch.setenv(rr.RECORD_ENV, "on")
        monkeypatch.setenv(rr.RECORD_DIR_ENV, str(recordDir))
        monkeypatch.setenv(rr.RECORD_RETENTION_ENV, "1")
        session = rs.RealtimeSession(SessionScope("t1", "s-clean"), owner="alice")
        status = session.start()
        assert not oldDir2.exists()
        rec = status["recording"]
        assert rec["last_cleanup"]["removed"] == 1
        assert freshDir.exists() and unrelated.exists()
        session.stop("done")
        assert Path(rec["session_dir"]).exists()

    def testRecordingPathSanitizedInsideRecordDir(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_recording as rr
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-path"
        monkeypatch.setenv(rr.RECORD_ENV, "on")
        monkeypatch.setenv(rr.RECORD_DIR_ENV, str(recordDir))
        session = rs.RealtimeSession(
            SessionScope("t/../evil", "sess/../../escape"), owner="alice",
        )
        status = session.start()
        sessionDir = Path(status["recording"]["session_dir"])
        assert sessionDir.resolve().parent == recordDir.resolve()
        assert ".." not in sessionDir.name
        assert "/" not in sessionDir.name and "\\" not in sessionDir.name
        session.stop("done")

    def testRuntimeAndHostStatusExposeRecordingState(self, tmp_path, monkeypatch):
        from neurova.computer_use import realtime_host as rh
        from neurova.computer_use import realtime_session as rs
        from neurova.computer_use import realtime_windows as rw
        from neurova.computer_use.scoped_state import SessionScope

        recordDir = tmp_path / "rec-runtime"
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD", "on")
        monkeypatch.setenv("NEUROVA_CU_REALTIME_RECORD_DIR", str(recordDir))
        scope = SessionScope("t1", "s-rt-rec")
        runtime = rw.WindowsRealtimeRuntime(
            scope, provider=rs.LocalDuplexProvider(), enableFrames=False, enableAudio=False,
        )
        status = runtime.start()
        assert status["media_policy"]["mode"] == "local_recording"
        assert status["media_policy"]["recording"]["active"] is True
        assert status["media_policy"]["recording"]["path"] == str(recordDir)
        summary = rw.activeRuntimeSummary("t1", "s-rt-rec")
        assert summary["media_policy"]["recording"]["active"] is True
        stopped = runtime.stop("done")
        assert stopped["media_policy"]["recording"]["active"] is False
        assert stopped["media_policy"]["recording"]["stop_reason"] == "done"

        async def _runHost():
            monkeypatch.setattr(rh, "negotiateRealtimeCapability", lambda **kw: {
                "available": True, "mode": "realtime_stream",
                "reason": "realtime_protocol_ready", "fallback": "",
                "model": "rt", "realtime": True, "stream_enabled": True,
                "voice_available": True, "max_fps": 10.0, "max_frame_edge": 960,
            })
            out = rh.startRealtimeForSession(
                SessionScope("t1", "s-host-rec"),
                provider=rs.LocalDuplexProvider(), enableFrames=False, enableAudio=False,
                owner="alice",
            )
            assert out["ok"] is True
            assert out["status"]["media_policy"]["recording"]["active"] is True
            assert out["status"]["media_policy"]["recording"]["path"] == str(recordDir)
            rh.stopRealtimeForSession(SessionScope("t1", "s-host-rec"), reason="done")

        import asyncio

        asyncio.run(_runHost())
