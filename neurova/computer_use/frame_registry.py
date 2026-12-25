"""桌面观测帧权威（P1-1，电脑操控对照评测；RA-1 快照令牌生命周期）

纪律：模型只对"刚看过的那一帧"下坐标——
- 观测（computer_screenshot / computer_som_snapshot / computer_wait）成功 → 签发新帧，旧帧自动失效；
- 变更动作成功 → 帧失效（画面已变，旧坐标不可信）；
- 坐标动作携带 frame_id 时校验：非当前帧 → stale_frame 拒绝
  （retry=reobserve，强制先重新观察）。

生命周期（RA-1）：
- 快速窗 30s 内直接放行（0ms 成本，不抓帧）；
- 弹性窗 30–300s：签发时带画面指纹（digest）且能与不可变 originDigest 比对
  汉明距 ≤ 5 → 原地续期（刷新 issuedAt / digest；firstIssuedAt / originDigest
  不动）；画面变了 → frame_changed；无法验证 → frame_expired（fail-closed）；
- 超过首次签发 300s 硬过期 → frame_expired；
- epoch（代次）：暂停/接管/远程绑定切换/屏幕元数据变化等控制面事件由既有
  单源调用 bumpEpoch 递增，旧帧 → frame_epoch_changed。

frame_id 省略 = 既有行为（REST / 用户口述坐标路径不受影响）——严格档由模型
按观测结果里的 frame_id 逐步启用。

会话分键（与 SOM 编号映射同一条会话隔离纪律），有界留存防长期运行无界增长。
本模块是帧事实的**唯一事实源**：不持屏幕元数据第二份（那取源自
compute_screen_metadata；这里只存签发的 metadata 与签名供诊断/判定用）。
"""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

#: 快速窗（秒）：0..30s 直接放行
FRAME_FAST_TTL_SECONDS = 30.0
#: 弹性窗上限（秒，自首次签发起）：30..300s 允许感知续期，超出硬过期
FRAME_ELASTIC_MAX_SECONDS = 300.0
#: 弹性续期允许的指纹汉明距上限（抗微噪声：光标/时钟抖动不误杀）
FRAME_ELASTIC_MAX_DISTANCE = 5

_LOCK = threading.RLock()
_frames: "OrderedDict[str, _FrameRecord]" = OrderedDict()
_epochs: Dict[str, int] = {}
_SESSIONS_KEPT = 64
_clockFn = time.monotonic

_NO_SESSION = "__no_session__"


@dataclass
class _FrameRecord:
    frameId: str
    issuedAt: float
    firstIssuedAt: float
    epoch: int
    digest: str = ""
    originDigest: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    screenSignature: str = ""


@dataclass(frozen=True)
class FrameVerdict:
    """帧新鲜度判定结果（reason 取 action_result 拒绝码词表或空）。"""

    ok: bool
    reason: str = ""
    detail: str = ""
    renewed: bool = False
    ageSeconds: float = 0.0


def _key(sessionKey: Optional[str]) -> str:
    return sessionKey or _NO_SESSION


def _currentEpoch(key: str) -> int:
    return int(_epochs.get(key, 1))


def frameDigest(pngBytes: Optional[bytes]) -> str:
    """小尺寸确定性画面指纹（9x8 灰度差分哈希，64bit 十六进制）。

    解码失败/空输入返回空串（调用方按"无指纹"处理，不臆造）。
    """
    if not pngBytes:
        return ""
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(pngBytes)).convert("L").resize((9, 8))
        px = img.load()
        bits = 0
        for y in range(8):
            for x in range(8):
                bits = (bits << 1) | (1 if px[x, y] > px[x + 1, y] else 0)
        gray = img.tobytes()
        mean = sum(gray) // max(1, len(gray))
        return f"{mean:02x}-{bits:016x}"
    except Exception:  # noqa: BLE001 - 坏帧/缺 PIL 按无指纹
        return ""


def _digestDistance(a: str, b: str) -> int:
    try:
        meanA, hashA = str(a).split("-", 1)
        meanB, hashB = str(b).split("-", 1)
        if abs(int(meanA, 16) - int(meanB, 16)) > 8:
            return 64  # 整体明暗跃变（纯色画面翻色等）直接判变化
        return (int(hashA, 16) ^ int(hashB, 16)).bit_count()
    except Exception:  # noqa: BLE001
        return 64


def screenSignature(screen: Any) -> str:
    """屏幕元数据可比较签名（两种既有形状归一：width/height 或 pixel_size）。"""
    if not isinstance(screen, dict):
        return ""
    width = screen.get("width")
    height = screen.get("height")
    if width is None or height is None:
        pixels = screen.get("pixel_size") or screen.get("screen_size") or []
        if isinstance(pixels, (list, tuple)) and len(pixels) >= 2:
            width = width if width is not None else pixels[0]
            height = height if height is not None else pixels[1]
    if width is None or height is None:
        return ""
    origin = screen.get("virtual_origin") or (0, 0)
    try:
        originPair = [int(origin[0]), int(origin[1])]
    except Exception:  # noqa: BLE001
        originPair = [0, 0]
    try:
        scale = round(float(screen.get("scale") or 1.0), 6)
    except Exception:  # noqa: BLE001
        scale = 1.0
    return f"{int(width)}x{int(height)}@{scale}:{originPair[0]},{originPair[1]}"


def _signatureFromMetadata(metadata: Optional[Dict[str, Any]]) -> str:
    if not isinstance(metadata, dict):
        return ""
    return screenSignature(metadata.get("screen"))


def _incrementEpoch(key: str) -> int:
    _epochs[key] = _currentEpoch(key) + 1
    return _epochs[key]


def issueFrame(
    sessionKey: Optional[str],
    metadata: Optional[Dict[str, Any]] = None,
    *,
    digest: Optional[str] = None,
) -> str:
    """签发新帧并设为该会话的当前帧（旧帧自动失效）。

    metadata（screen 元数据等）随帧签发留存于诊断面，不参与新鲜度判定；
    digest 为画面指纹（frameDigest 产出），供弹性窗感知续期/变化判定。
    屏幕元数据签名变化时递增本会话 epoch（分辨率/多屏布局变化即旧帧代次失效）。
    """
    frameId = f"f-{uuid.uuid4().hex[:12]}"
    key = _key(sessionKey)
    now = float(_clockFn())
    meta = dict(metadata) if isinstance(metadata, dict) else {}
    signature = _signatureFromMetadata(meta)
    digestStr = str(digest or "")
    with _LOCK:
        previous = _frames.get(key)
        if (
            previous is not None
            and signature
            and previous.screenSignature
            and previous.screenSignature != signature
        ):
            _incrementEpoch(key)
        epoch = _currentEpoch(key)
        _frames[key] = _FrameRecord(
            frameId=frameId,
            issuedAt=now,
            firstIssuedAt=now,
            epoch=epoch,
            digest=digestStr,
            originDigest=digestStr,
            metadata=meta,
            screenSignature=signature,
        )
        _frames.move_to_end(key)
        while len(_frames) > _SESSIONS_KEPT:
            evicted, _ = _frames.popitem(last=False)
            _epochs.pop(evicted, None)
    return frameId


def invalidateFrame(sessionKey: Optional[str]) -> None:
    """变更动作成功后调用：画面已变，本会话当前帧作废。"""
    with _LOCK:
        _frames.pop(_key(sessionKey), None)


def bumpEpoch(sessionKey: Optional[str] = None) -> None:
    """递增代次：sessionKey 指定时只失效该会话；None=全会话（租户急停/全局切换）。"""
    with _LOCK:
        if sessionKey is None:
            for key in set(_frames) | set(_epochs):
                _incrementEpoch(key)
        else:
            _incrementEpoch(_key(sessionKey))


def needsLiveCheck(
    sessionKey: Optional[str], frameId: Optional[str], *, now: Optional[float] = None
) -> bool:
    """帧处于弹性窗且带 originDigest：调用方需抓当前帧算指纹后再 validateFrame。"""
    if not frameId:
        return False
    key = _key(sessionKey)
    current = float(_clockFn()) if now is None else float(now)
    with _LOCK:
        record = _frames.get(key)
        if record is None or record.frameId != str(frameId):
            return False
        if record.epoch != _currentEpoch(key):
            return False
        if not record.originDigest:
            return False
        age = max(0.0, current - record.issuedAt)
        total = max(0.0, current - record.firstIssuedAt)
        return (
            FRAME_FAST_TTL_SECONDS < age <= FRAME_ELASTIC_MAX_SECONDS
            and total <= FRAME_ELASTIC_MAX_SECONDS
        )


def validateFrame(
    sessionKey: Optional[str],
    frameId: Optional[str],
    *,
    now: Optional[float] = None,
    currentDigest: Optional[str] = None,
    screenSignature: Optional[str] = None,
) -> FrameVerdict:
    """帧新鲜度完整判定（快速窗/弹性续期/硬过期/代次/画面变化）。"""
    if not frameId:
        return FrameVerdict(False, "stale_frame", "未携带 frame_id")
    key = _key(sessionKey)
    current = float(_clockFn()) if now is None else float(now)
    fid = str(frameId)
    with _LOCK:
        record = _frames.get(key)
        if record is None or record.frameId != fid:
            return FrameVerdict(False, "stale_frame", "帧已失效或未知")
        age = max(0.0, current - record.issuedAt)
        total = max(0.0, current - record.firstIssuedAt)
        if record.epoch != _currentEpoch(key):
            return FrameVerdict(
                False, "frame_epoch_changed", "控制面状态已变化（代次失效）", ageSeconds=age
            )
        if (
            screenSignature
            and record.screenSignature
            and record.screenSignature != screenSignature
        ):
            _incrementEpoch(key)
            return FrameVerdict(
                False, "frame_epoch_changed", "屏幕元数据已变化（分辨率/布局切换）", ageSeconds=age
            )
        if age <= FRAME_FAST_TTL_SECONDS and total <= FRAME_ELASTIC_MAX_SECONDS:
            return FrameVerdict(True, ageSeconds=age)
        if total > FRAME_ELASTIC_MAX_SECONDS:
            return FrameVerdict(
                False, "frame_expired", "观测帧超过弹性窗上限", ageSeconds=age
            )
        if not record.originDigest or not currentDigest:
            return FrameVerdict(
                False,
                "frame_expired",
                "观测帧已离开快速窗且无法核验画面未变",
                ageSeconds=age,
            )
        if _digestDistance(record.originDigest, str(currentDigest)) <= FRAME_ELASTIC_MAX_DISTANCE:
            record.issuedAt = current
            record.digest = str(currentDigest)
            return FrameVerdict(True, renewed=True, ageSeconds=age)
        return FrameVerdict(
            False, "frame_changed", "画面自观测帧签发后已变化", ageSeconds=age
        )


def checkFresh(sessionKey: Optional[str], frameId: Optional[str]) -> Tuple[bool, str]:
    """兼容取数口：返回 (ok, 拒绝码)；等价于 validateFrame 无实帧指纹的判定。"""
    if not frameId:
        return False, "stale_frame"
    verdict = validateFrame(sessionKey, frameId)
    if verdict.ok:
        return True, ""
    return False, verdict.reason or "stale_frame"


def latestFrameId(sessionKey: Optional[str]) -> str:
    """当前帧 id（无帧返回空串）——供结果回带与诊断。"""
    with _LOCK:
        record = _frames.get(_key(sessionKey))
        return record.frameId if record is not None else ""


def frameInfo(sessionKey: Optional[str]) -> Optional[Dict[str, Any]]:
    """当前帧记录只读视图（诊断/测试；metadata 不参与新鲜度判定）。"""
    with _LOCK:
        record = _frames.get(_key(sessionKey))
        if record is None:
            return None
        return {
            "frameId": record.frameId,
            "issuedAt": record.issuedAt,
            "firstIssuedAt": record.firstIssuedAt,
            "epoch": record.epoch,
            "digest": record.digest,
            "originDigest": record.originDigest,
            "metadata": dict(record.metadata),
            "screenSignature": record.screenSignature,
        }


def _latestBySession(sessionKey: Optional[str]) -> Optional[str]:
    """测试取数口：返回会话当前帧 id 或 None（超界逐出亦为 None）。"""
    with _LOCK:
        record = _frames.get(_key(sessionKey))
        return record.frameId if record is not None else None


def resetForTest() -> None:
    """测试隔离：清空全部帧/代次状态并恢复系统单调钟（生产勿调）。"""
    global _clockFn
    with _LOCK:
        _frames.clear()
        _epochs.clear()
        _clockFn = time.monotonic


def _setClockForTest(fn) -> None:
    """测试注入时钟（None=恢复系统单调钟；生产勿调）。"""
    global _clockFn
    _clockFn = fn if fn is not None else time.monotonic


__all__ = [
    "FRAME_FAST_TTL_SECONDS",
    "FRAME_ELASTIC_MAX_SECONDS",
    "FRAME_ELASTIC_MAX_DISTANCE",
    "FrameVerdict",
    "frameDigest",
    "screenSignature",
    "issueFrame",
    "invalidateFrame",
    "bumpEpoch",
    "needsLiveCheck",
    "validateFrame",
    "checkFresh",
    "latestFrameId",
    "frameInfo",
    "resetForTest",
]
