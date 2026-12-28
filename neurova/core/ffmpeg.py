# -*- coding: utf-8 -*-
"""FFmpeg 引导器（批次5，用户决策：不打包，首次启动自动下载）。

Neurova 安装包不含 FFmpeg（打包包含项属用户硬约束决策）；一键成片的真合成
依赖 ffmpeg 二进制。本模块提供：

- ``resolve_ffmpeg_path(preferred)``：解析可用 ffmpeg——显式路径 >
  env NEUROVA_FFMPEG_PATH > 托管下载件（data/tools/ffmpeg/）> 系统 PATH；
- ``ensure_ffmpeg()``：三处全不可得才从官方 ffmpeg-static 构建下载单文件
  （免解压），主源 npmmirror（国内可达），回退 GitHub release；
  下载后必须先核验可信 SHA256，再经 ``-version`` 真实校验才移入托管目录——校验失败绝不就位；
- ``start_ffmpeg_bootstrap()``：随服务启动的后台任务（不阻塞启动路径，
  系统已有 ffmpeg 时零下载零网络）；NEUROVA_FFMPEG_AUTODOWNLOAD=0 可关。

任一环节失败只 warning 留痕，不炸服务：compose 节点自动落 slideshow
manifest 诚实降级（见 collaboration/neurflow/drama_nodes.py）。
"""
from __future__ import annotations

import array
import asyncio
import hashlib
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import List, Optional

from neurova.core.logger import get_logger
from neurova.core.data_root import get_data_root

logger = get_logger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MANAGED_DIR = get_data_root() / "tools" / "ffmpeg"

BINARY_NAME = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"

# ffmpeg-static 构建版本（asset 命名 ffmpeg-<platform>-<arch>，单文件可执行）
DEFAULT_TAG = "b6.0"
EXPECTED_BINARY_SHA256 = {
    "win32-x64": "e9fd5e711debab9d680955fc1e38a2c1160fd280b144476cc3f62bc43ef49db1",
    "darwin-x64": "cfe20936c83ecf5d68e424b87e8cc45b24dd6be81787810123bb964a0df686f9",
    "darwin-arm64": "a90e3db6a3fd35f6074b013f948b1aa45b31c6375489d39e572bea3f18336584",
    "linux-x64": "ed652b2f32e0851d1946894fb8333f5b677c1b2ce6b9d187910a67f8b99da028",
    "linux-arm64": "237800b37bb65a81ad47871c6c8b7c45c0a3ca62a5b3f9d2a7a9a2dd9a338271",
}
_MIRROR_TMPL = "https://registry.npmmirror.com/-/binary/ffmpeg-static/{tag}/ffmpeg-{asset}"
_GITHUB_TMPL = "https://github.com/eugeneware/ffmpeg-static/releases/download/{tag}/ffmpeg-{asset}"


def managed_path() -> Path:
    return MANAGED_DIR / BINARY_NAME


def _asset_name() -> str:
    sysname = platform.system()
    machine = (platform.machine() or "").lower()
    if sysname == "Windows":
        return "win32-arm64" if "arm" in machine else "win32-x64"
    if sysname == "Darwin":
        return "darwin-arm64" if machine == "arm64" else "darwin-x64"
    return "linux-arm64" if machine in ("arm64", "aarch64") else "linux-x64"


def download_url_candidates() -> List[str]:
    """下载源列表（env NEUROVA_FFMPEG_URL 可整体覆盖为单一源）。"""
    override = (os.environ.get("NEUROVA_FFMPEG_URL") or "").strip()
    if override:
        return [override]
    tag = (os.environ.get("NEUROVA_FFMPEG_TAG") or DEFAULT_TAG).strip() or DEFAULT_TAG
    asset = _asset_name()
    return [_MIRROR_TMPL.format(tag=tag, asset=asset), _GITHUB_TMPL.format(tag=tag, asset=asset)]


def expectedBinarySha256() -> str:
    """返回下载前必须固定的摘要；自定义构建无显式摘要时拒绝继续。"""
    override = (os.environ.get("NEUROVA_FFMPEG_SHA256") or "").strip().lower()
    if override:
        if len(override) == 64 and all(char in "0123456789abcdef" for char in override):
            return override
        logger.warning("NEUROVA_FFMPEG_SHA256 不是合法 SHA256，拒绝自动下载")
        return ""
    tag = (os.environ.get("NEUROVA_FFMPEG_TAG") or DEFAULT_TAG).strip() or DEFAULT_TAG
    if tag != DEFAULT_TAG:
        return ""
    return EXPECTED_BINARY_SHA256.get(_asset_name(), "")


def _verifyBinarySha256(path: Path, expected: str) -> bool:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as binary:
            for chunk in iter(lambda: binary.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest() == expected
    except OSError as e:
        logger.warning("FFmpeg 摘要读取失败: %s", e)
        return False


def _is_exec_file(p: str) -> bool:
    try:
        return bool(p) and Path(p).is_file()
    except OSError:
        return False


def resolve_ffmpeg_path(preferred: str = "") -> str:
    """解析当前可用的 ffmpeg 可执行路径；不可得返回空串。"""
    for cand in (
        preferred,
        (os.environ.get("NEUROVA_FFMPEG_PATH") or "").strip(),
        str(managed_path()),
    ):
        if _is_exec_file(cand):
            return cand
    found = shutil.which("ffmpeg")
    return found or ""


async def _download_to(url: str, dest: Path) -> bool:
    """流式下载单文件到调用方给定的**私有临时路径**；失败返回 False 并清残件。

    不在本函数发布到托管可执行路径：校验通过后的原子换名由 `ensure_ffmpeg`
    负责（CORE-08——原实现在下载结束时直接 `tmp.replace(托管路径)`，等于先
    给出可执行落点再校验）。`dest` 由调用方以唯一临时名创建，并发下载不再
    共用固定 `.part` 互相覆盖。
    """
    import aiohttp

    try:
        timeout = aiohttp.ClientTimeout(total=900, sock_read=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url) as resp:
                if resp.status >= 400:
                    logger.warning("FFmpeg 下载源 HTTP %s: %s", resp.status, url)
                    return False
                with open(dest, "wb") as f:
                    async for chunk in resp.content.iter_chunked(1 << 20):
                        f.write(chunk)
        return True
    except Exception as e:  # noqa: BLE001 — 单源失败换下一候选
        logger.warning("FFmpeg 下载失败(%s): %s", url, e)
        dest.unlink(missing_ok=True)
        return False


def _verify_binary(path: Path) -> bool:
    """下载件真实校验：-version 可执行且返回 0，否则视为无效。

    阻塞子进程（`timeout=20`，本机实测 42–45ms）——从 `async def` 里调它要过
    `asyncio.to_thread`，否则校验期间整个事件循环停摆（§6-98）。
    """
    try:
        proc = subprocess.run([str(path), "-version"], capture_output=True, timeout=20, check=False)
        return proc.returncode == 0
    except Exception as e:  # noqa: BLE001
        logger.warning("FFmpeg 校验执行失败: %s", e)
        return False


_download_lock: Optional[asyncio.Lock] = None


async def ensure_ffmpeg() -> str:
    """确保 ffmpeg 可得：已可得直接返回；否则自动下载（幂等、单飞锁）。

    Returns:
        可用 ffmpeg 路径；不可得/被禁用时返回空串（调用侧诚实降级）。
    """
    if (os.environ.get("NEUROVA_FFMPEG_AUTODOWNLOAD") or "").strip() == "0":
        return resolve_ffmpeg_path()

    existing = resolve_ffmpeg_path()
    if existing:
        return existing

    global _download_lock
    if _download_lock is None:
        _download_lock = asyncio.Lock()
    async with _download_lock:
        existing = resolve_ffmpeg_path()  # 等锁期间可能已有并发下载完成
        if existing:
            return existing
        expectedHash = expectedBinarySha256()
        if not expectedHash:
            logger.warning(
                "FFmpeg 自动下载缺少可信 SHA256（自定义构建须设置 NEUROVA_FFMPEG_SHA256），拒绝下载"
            )
            return ""
        MANAGED_DIR.mkdir(parents=True, exist_ok=True)
        for url in download_url_candidates():
            logger.info("FFmpeg 不在本机，开始下载（%s）…", url)
            target = managed_path()
            # 下载到私有唯一临时件 → 校验 → 原子发布；校验通过前托管路径不出现（CORE-08）。
            fd, tmpName = tempfile.mkstemp(
                dir=str(MANAGED_DIR), prefix=".ffmpeg-", suffix=".part"
            )
            os.close(fd)
            tmp = Path(tmpName)
            if not await _download_to(url, tmp):
                tmp.unlink(missing_ok=True)
                continue
            if not await asyncio.to_thread(_verifyBinarySha256, tmp, expectedHash):
                logger.warning("FFmpeg 下载文件 SHA256 不匹配，丢弃：%s", url)
                tmp.unlink(missing_ok=True)
                continue
            try:
                tmp.chmod(tmp.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            except OSError:
                pass
            if await asyncio.to_thread(_verify_binary, tmp):
                try:
                    os.replace(tmp, target)
                except OSError as e:
                    logger.warning("FFmpeg 校验通过但发布失败: %s", e)
                    tmp.unlink(missing_ok=True)
                    continue
                size_mb = target.stat().st_size / (1 << 20)
                logger.info("FFmpeg 下载完成并通过校验：%s（%.1f MB）", target, size_mb)
                return str(target)
            logger.warning("FFmpeg 下载文件未通过 -version 校验，丢弃：%s", url)
            tmp.unlink(missing_ok=True)
        logger.warning("FFmpeg 自动下载失败（全部候选源），成片合成将降级为连播清单")
        return ""


_bootstrap_task: Optional[asyncio.Task] = None


def start_ffmpeg_bootstrap() -> Optional[asyncio.Task]:
    """服务启动挂钩：后台确保 ffmpeg（系统已有则零下载；不阻塞启动事件循环）。"""
    global _bootstrap_task
    if _bootstrap_task is not None and not _bootstrap_task.done():
        return _bootstrap_task
    if (os.environ.get("NEUROVA_FFMPEG_AUTODOWNLOAD") or "").strip() == "0":
        return None
    if resolve_ffmpeg_path():
        logger.info("FFmpeg 已可用：%s", resolve_ffmpeg_path())
        return None

    async def _bg() -> None:
        await ensure_ffmpeg()

    _bootstrap_task = asyncio.create_task(_bg(), name="ffmpeg-bootstrap")
    logger.info("FFmpeg 首次启动自动下载已排队（后台，不阻塞服务）")
    return _bootstrap_task


# ── A5：字幕烧录支撑（subtitles filter 转义 / 中文字体探测 / 两步烧录）──

_CJK_FONT_NAMES = ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "simsun.ttc",
                   "simfang.ttf", "NotoSansCJKsc-Regular.otf", "NotoSansCJK-Regular.ttc")


def escape_subtitles_path(p) -> str:
    """subtitles filter 的 filename 转义（实测 ffmpeg b6.0 多形态对照）：
    反斜杠→正斜杠 + 冒号转义为 ``\\:``——filter 层以未转义 ``:`` 分参数，
    盘符 ``E:`` 会被截成 ``E``（报 "parse as image size" 的假 Invalid argument）；
    外层单引号保护空格。含单引号会破坏引号结构，诚实拒绝（ValueError）
    而非拼出错误命令——Studio 生成名可控，出现即异常。"""
    s = str(p).replace("\\", "/")
    if "'" in s:
        raise ValueError(f"字幕路径含单引号，拒绝烧录: {s}")
    return s.replace(":", "\\:")


# 判据是"含汉字字形"的明确限定词，不是字体家族名。`notosans` 只是家族名：
# 纯拉丁的 NotoSans[wght].ttf 在全新 Debian/Ubuntu 镜像里预装，按家族名命中
# 会把它当"有中文字体"，渲染出方框——正是本模块最忌讳的"假成功"。
# 故只认 CJK 变体名（NotoSansCJK… / NotoSansSC… 、SourceHan…）与
# 明确的中文字体族（文泉驿 wqy / wenquanyi）。
_CJK_NAME_MARKERS = ("cjk", "wenquanyi", "wqy", "sourcehan", "source-han",
                     "notosanssc", "notosanstc", "notosansjp", "notosanskr",
                     "notoserifsc", "notoseriftc", "notoserifcjk")


def _is_cjk_font_name(name: str) -> bool:
    """文件名是否指向含汉字字形的字体（按明确限定词判定，不用家族名）。"""
    return any(marker in name for marker in _CJK_NAME_MARKERS)


def _cjk_font_candidates() -> List[Path]:
    """各平台常见中文字体路径（纯文件探测，不依赖 fc-list——pf1 教训：
    无中文字体时烧录只会得到方框假成功，必须先探测再决定烧或不烧）。"""
    if os.name == "nt":
        fonts = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Fonts"
        return [fonts / n for n in _CJK_FONT_NAMES]
    if platform.system() == "Darwin":
        return [Path("/System/Library/Fonts/PingFang.ttc"),
                Path("/System/Library/Fonts/Supplemental/Songti.ttc")]
    hits: List[Path] = []
    for root in ("/usr/share/fonts", "/usr/local/share/fonts"):
        if not os.path.isdir(root):
            continue
        for f in Path(root).rglob("*"):
            name = f.name.lower()
            if f.suffix in (".ttc", ".ttf", ".otf") and _is_cjk_font_name(name):
                hits.append(f)
    return hits


def find_cjk_font():
    """第一个真实存在的中文字体路径，没有则 None。

    公开口：字幕烧录与 PDF 出件共用同一探测口径——两处踩的是同一个坑
    （没有中文字体时照常出件，得到的是方框"假成功"）。
    """
    return next((p for p in _cjk_font_candidates() if p.is_file()), None)


def has_cjk_font() -> bool:
    return find_cjk_font() is not None


def burn_subtitles(ffmpeg: str, in_path, srt_path, out_path,
                   timeout: int = 600) -> "tuple[bool, str]":
    """第二步烧录：``-i in -vf subtitles=<esc> -c:a copy out``。
    失败不抛（调用方回退无字幕成片 + warning），返回 (ok, err_tail)。"""
    try:
        esc = escape_subtitles_path(srt_path)
    except ValueError as e:
        return False, str(e)
    cmd = [ffmpeg, "-y", "-i", str(in_path),
           "-vf", f"subtitles=filename='{esc}'",
           "-c:a", "copy", str(out_path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:200]
    ok = proc.returncode == 0 and Path(out_path).is_file()
    return ok, "" if ok else (proc.stderr or b"")[-200:].decode(errors="ignore")


def probe_has_audio(ffmpeg: str, media_path) -> bool:
    """主片是否自带音轨（混音滤镜选择依据）。ffmpeg 无输出参数时 rc=1 但
    stderr 含流枚举——以 'Audio:' 标记判断，误判代价低（两形态均真执行）。"""
    try:
        proc = subprocess.run([ffmpeg, "-i", str(media_path)],
                              capture_output=True, timeout=60, check=False)
    except Exception:  # noqa: BLE001
        return False
    return b"Audio:" in (proc.stderr or b"")


def mix_bgm(ffmpeg: str, main_path, bgm_path, out_path, has_audio: bool,
            volume: float = 0.35, timeout: int = 600) -> "tuple[bool, str]":
    """A3：BGM 混音（用户提供的循环乐轨，非 AI 生成）。主片有音轨 →
    amix（BGM 压至 volume 后与原声混合）；主片静音（wan 系常见）→ 直接映射
    BGM 音轨。失败不抛，返回 (ok, err_tail) 由调用方降级。"""
    cmd = [ffmpeg, "-y", "-i", str(main_path), "-i", str(bgm_path)]
    if has_audio:
        cmd += ["-filter_complex",
                f"[1:a]volume={volume}[bg];[0:a][bg]amix=inputs=2:duration=first"
                ":dropout_transition=0[a]",
                "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac"]
    else:
        cmd += ["-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-shortest"]
    cmd.append(str(out_path))
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:200]
    ok = proc.returncode == 0 and Path(out_path).is_file()
    return ok, "" if ok else (proc.stderr or b"")[-200:].decode(errors="ignore")


# ── 飞书语音气泡：TTS 产物 → opus（libopus / 单声道 / 16kHz） ──────────────

_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")


def _parseDurationMs(text: str) -> int:
    """从 ffmpeg 日志文本取时长（毫秒）；取不到返回 0（上传 duration 字段可选）。"""
    match = _DURATION_RE.search(text or "")
    if not match:
        return 0
    hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
    return int(round((hours * 3600 + minutes * 60 + seconds) * 1000))


def encodeVoiceOpus(input_path, output_path, timeout: int = 60,
                    sampleRate: int = 16000, bitrate: str = "32k") -> "tuple[bool, str, int]":
    """把 TTS 音频转成 opus（libopus / 单声道）。

    飞书语音气泡要求 16kHz；Discord 语音消息客户端用 48kHz 32kbps OGG Opus，
    由调用方传 ``sampleRate=48000`` 覆盖。返回 (ok, errTail, durationMs)；
    ffmpeg 不可得/转码失败/空产物一律 (False, 原因, 0)，不抛。
    """
    ffmpeg = resolve_ffmpeg_path()
    if not ffmpeg:
        return False, "ffmpeg 不可用", 0
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-i", str(input_path),
        "-vn", "-c:a", "libopus", "-ac", "1", "-ar", str(int(sampleRate)),
        "-b:a", str(bitrate),
        str(output_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except Exception as e:  # noqa: BLE001 — 转码失败回退由调用方处理
        return False, str(e)[:200], 0
    stderr = (proc.stderr or b"").decode(errors="ignore")
    try:
        size = Path(output_path).stat().st_size
    except OSError:
        size = 0
    if proc.returncode != 0 or size <= 0:
        return False, (stderr[-200:] or f"ffmpeg rc={proc.returncode}"), 0
    return True, "", _parseDurationMs(stderr)


def encodeVoiceAmr(input_path, output_path, timeout: int = 60) -> "tuple[bool, str, int]":
    """把 TTS 音频转成企业微信语音消息要求的 AMR-NB（libopencore_amrnb /
    单声道 / 8000Hz / 12.2kbps）。返回 (ok, errTail, durationMs)，不抛。"""
    ffmpeg = resolve_ffmpeg_path()
    if not ffmpeg:
        return False, "ffmpeg 不可用", 0
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-i", str(input_path),
        "-vn", "-c:a", "libopencore_amrnb", "-ac", "1", "-ar", "8000",
        "-b:a", "12.2k", "-f", "amr", str(output_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:200], 0
    stderr = (proc.stderr or b"").decode(errors="ignore")
    try:
        size = Path(output_path).stat().st_size
    except OSError:
        size = 0
    if proc.returncode != 0 or size <= 0:
        return False, (stderr[-200:] or f"ffmpeg rc={proc.returncode}"), 0
    return True, "", _parseDurationMs(stderr)


_WAVEFORM_SAMPLE_RATE = 8000
_WAVEFORM_BUCKET_SAMPLES = 800  # 100ms @8k 单声道 s16le
_WAVEFORM_CHUNK_BYTES = 64 * 1024


def audioWaveform(input_path, maxPoints: int = 256, timeout: int = 60) -> bytes:
    """生成 Discord 语音消息的 waveform（每 100ms 至多 1 字节，最多 256 点）。

    解码为 8k 单声道 s16le 后按桶取峰值幅度映射为 0-255 字节；ffmpeg 不可得
    或解码失败返回 b""（调用方诚实失败，不伪造波形）。

    解码流按固定块增量读取（Popen stdout 流式，不把整段 PCM 一次性
    capture_output 进内存——1h 音频约 57MB）；按 100ms（800 采样）聚峰值桶，
    桶数超过 maxPoints 时再等分合并到 maxPoints 个。超时由看门狗计时器 kill
    子进程，字节跨块未对齐时用残余缓冲拼接。
    """
    ffmpeg = resolve_ffmpeg_path()
    if not ffmpeg:
        return b""
    cmd = [ffmpeg, "-v", "error", "-i", str(input_path),
           "-ac", "1", "-ar", str(_WAVEFORM_SAMPLE_RATE), "-f", "s16le", "-"]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        return b""

    timedOut = False

    def _killOnTimeout() -> None:
        nonlocal timedOut
        timedOut = True
        try:
            proc.kill()
        except Exception:  # noqa: BLE001 - 进程可能已退出
            pass

    watchdog = threading.Timer(timeout, _killOnTimeout) if timeout and timeout > 0 else None
    if watchdog is not None:
        watchdog.daemon = True
        watchdog.start()

    peaks: List[int] = []
    pending = b""
    bucketPeak = 0
    bucketSamples = 0
    try:
        stdout = proc.stdout
        while True:
            chunk = stdout.read(_WAVEFORM_CHUNK_BYTES) if stdout is not None else b""
            if not chunk:
                break
            buf = pending + chunk
            usable = len(buf) // 2 * 2
            pending = buf[usable:]
            if not usable:
                continue
            samples = array.array("h")
            samples.frombytes(buf[:usable])
            for value in samples:
                mag = -value if value < 0 else value
                if mag > bucketPeak:
                    bucketPeak = mag
                bucketSamples += 1
                if bucketSamples >= _WAVEFORM_BUCKET_SAMPLES:
                    peaks.append(bucketPeak)
                    bucketPeak = 0
                    bucketSamples = 0
    finally:
        if watchdog is not None:
            watchdog.cancel()
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:  # noqa: BLE001 - 关闭管道失败不影响结果判定
            pass
    returncode = proc.wait()
    if bucketSamples > 0:
        peaks.append(bucketPeak)
    if timedOut or returncode != 0 or not peaks:
        return b""
    if maxPoints > 0 and len(peaks) > maxPoints:
        total = len(peaks)
        peaks = [
            max(peaks[i * total // maxPoints:(i + 1) * total // maxPoints] or [0])
            for i in range(maxPoints)
        ]
    elif maxPoints <= 0:
        return b""
    return bytes(min(255, int(peak * 255 / 32768)) for peak in peaks)
