# -*- coding: utf-8 -*-
"""飞书语音气泡的 opus 转码支撑（core/ffmpeg 扩展）。

契约：
- `encodeVoiceOpus` 固定 libopus / 单声道 / 16000Hz（飞书上传要求），
  返回 (ok, errTail, durationMs)；时长从 ffmpeg stderr 的 Duration 解析，
  取不到给 0；
- ffmpeg 不可得 / 非零退出 / 产物为空一律诚实 (False, ...)，由调用方回退文件消息。
"""

from pathlib import Path

import pytest

from neurova.core import ffmpeg as ff


class TestEncodeVoiceOpus:
    def test_buildsExpectedCommandAndParsesDuration(self, tmp_path, monkeypatch):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(list(cmd))
            Path(cmd[-1]).write_bytes(b"OggS-fake-opus")
            stderr = b"Input #0, wav\n  Duration: 00:00:02.50, start: 0.000000, bitrate: 32 kb/s\n"
            return type("P", (), {"returncode": 0, "stderr": stderr})()

        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "/x/ffmpeg")
        monkeypatch.setattr(ff.subprocess, "run", fake_run)
        src = tmp_path / "tts.wav"
        src.write_bytes(b"RIFF")
        out = tmp_path / "tts.opus"

        ok, err, durationMs = ff.encodeVoiceOpus(str(src), str(out))

        assert ok is True and err == "" and durationMs == 2500
        cmd = calls[0]
        assert cmd[0] == "/x/ffmpeg"
        assert cmd[cmd.index("-i") + 1] == str(src)
        assert cmd[cmd.index("-c:a") + 1] == "libopus"
        assert cmd[cmd.index("-ac") + 1] == "1"
        assert cmd[cmd.index("-ar") + 1] == "16000"
        assert cmd[-1] == str(out)

    def test_missingFfmpegReturnsHonestFailure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "")
        ok, err, durationMs = ff.encodeVoiceOpus(str(tmp_path / "a.wav"), str(tmp_path / "a.opus"))
        assert ok is False and "ffmpeg" in err.lower()
        assert durationMs == 0

    def test_nonzeroExitReturnsFalseWithStderr(self, tmp_path, monkeypatch):
        def fake_run(cmd, **kw):
            return type("P", (), {"returncode": 1, "stderr": b"Unknown encoder 'libopus'"})

        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "/x/ffmpeg")
        monkeypatch.setattr(ff.subprocess, "run", fake_run)
        ok, err, durationMs = ff.encodeVoiceOpus(str(tmp_path / "a.wav"), str(tmp_path / "a.opus"))
        assert ok is False and "libopus" in err
        assert durationMs == 0

    def test_realFfmpegProducesOggOpus(self, tmp_path):
        """真 ffmpeg 集成：真 WAV → 真 opus（OggS 头），无 ffmpeg 环境跳过。"""
        if not ff.resolve_ffmpeg_path():
            pytest.skip("本机无 ffmpeg")
        import wave

        wav = tmp_path / "real.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 3200)  # 0.2s
        out = tmp_path / "real.opus"

        ok, err, durationMs = ff.encodeVoiceOpus(str(wav), str(out))

        assert ok is True, f"真转码失败: {err}"
        data = out.read_bytes()
        assert data[:4] == b"OggS", "产物不是 Ogg/Opus"
        assert len(data) > 100
        assert durationMs > 0, "未解析到音频时长"

    def test_sampleRateOverrideForDiscord(self, tmp_path, monkeypatch):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(list(cmd))
            Path(cmd[-1]).write_bytes(b"OggS")
            return type("P", (), {"returncode": 0, "stderr": b"Duration: 00:00:01.00\n"})()

        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "/x/ffmpeg")
        monkeypatch.setattr(ff.subprocess, "run", fake_run)
        ok, err, durationMs = ff.encodeVoiceOpus(
            str(tmp_path / "a.wav"), str(tmp_path / "a.ogg"), sampleRate=48000
        )
        assert ok is True and durationMs == 1000
        cmd = calls[0]
        assert cmd[cmd.index("-ar") + 1] == "48000"
        assert cmd[cmd.index("-c:a") + 1] == "libopus"


class TestEncodeVoiceAmr:
    def test_buildsAmrCommandAndParsesDuration(self, tmp_path, monkeypatch):
        calls = []

        def fake_run(cmd, **kw):
            calls.append(list(cmd))
            Path(cmd[-1]).write_bytes(b"#!AMR\nfake")
            return type("P", (), {"returncode": 0, "stderr": b"Duration: 00:00:03.00, start: 0\n"})()

        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "/x/ffmpeg")
        monkeypatch.setattr(ff.subprocess, "run", fake_run)
        ok, err, durationMs = ff.encodeVoiceAmr(
            str(tmp_path / "a.wav"), str(tmp_path / "a.amr")
        )
        assert ok is True and err == "" and durationMs == 3000
        cmd = calls[0]
        assert cmd[cmd.index("-c:a") + 1] == "libopencore_amrnb"
        assert cmd[cmd.index("-ar") + 1] == "8000"
        assert cmd[cmd.index("-ac") + 1] == "1"
        assert cmd[cmd.index("-f") + 1] == "amr"
        assert cmd[-1] == str(tmp_path / "a.amr")

    def test_missingFfmpegReturnsHonestFailure(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "")
        ok, err, durationMs = ff.encodeVoiceAmr(str(tmp_path / "a.wav"), str(tmp_path / "a.amr"))
        assert ok is False and "ffmpeg" in err.lower()
        assert durationMs == 0

    def test_realFfmpegProducesAmr(self, tmp_path):
        if not ff.resolve_ffmpeg_path():
            pytest.skip("本机无 ffmpeg")
        import wave

        wav = tmp_path / "real.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 3200)
        out = tmp_path / "real.amr"
        ok, err, durationMs = ff.encodeVoiceAmr(str(wav), str(out))
        assert ok is True, f"真 AMR 转码失败: {err}"
        assert out.read_bytes()[:5] == b"#!AMR\n", "产物不是 AMR"
        assert durationMs > 0


class TestAudioWaveform:
    def test_downSamplesPcmIntoByteBuckets(self, tmp_path, monkeypatch):
        import array

        pcm = array.array("h", [0, 32767, -32768, 0] * 1000)  # 4000 samples @8k = 0.5s
        raw = pcm.tobytes()

        class ChunkedStdout:
            def __init__(self, data, maxChunk):
                self._data = bytes(data)
                self._pos = 0
                self._maxChunk = maxChunk
                self.readSizes = []

            def read(self, n=-1):
                self.readSizes.append(n)
                if self._pos >= len(self._data):
                    return b""
                limit = n if n and n > 0 else len(self._data)
                take = min(len(self._data) - self._pos, limit, self._maxChunk)
                out = self._data[self._pos:self._pos + take]
                self._pos += take
                return out

            def close(self):
                pass

        streams = []

        class FakePopen:
            def __init__(self, cmd, **kw):
                self.kw = kw
                # 奇数块宽（7 字节）检验跨块采样的字节对齐
                self.stdout = ChunkedStdout(raw, 7)
                streams.append(self.stdout)
                self.returncode = 0

            def wait(self):
                return self.returncode

            def kill(self):
                self.returncode = -9

        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "/x/ffmpeg")
        monkeypatch.setattr(ff.subprocess, "Popen", FakePopen)
        wave_bytes = ff.audioWaveform(str(tmp_path / "a.wav"), maxPoints=256)
        assert 1 <= len(wave_bytes) <= 256
        assert all(0 <= b <= 255 for b in wave_bytes)
        assert max(wave_bytes) > 200, "峰值未反映 PCM 幅度"
        reads = streams[0].readSizes
        assert reads and all(0 < n <= 65536 for n in reads), (
            f"未按块读取 PCM（capture_output 全量载入）: {reads[:5]}"
        )

    def test_missingFfmpegReturnsEmpty(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ff, "resolve_ffmpeg_path", lambda preferred="": "")
        assert ff.audioWaveform(str(tmp_path / "a.wav")) == b""
