# -*- coding: utf-8 -*-
"""CLI 跨进程快照持久化（AD-5 断链修复）。

`python -m neurova.computer_use` 每条命令一个进程；快照会话原本只活在
DesktopUIAManager 的进程内字典里，`dom-snapshot` 之后另起进程 `click-element`
必然「尚无桌面快照」。本模块只负责把 manager 导出的公开快照（不含 COM 句柄）
落到数据根，并在动作前读回；控件重解析由 manager._ensureLiveControl 负责。

落点：`<数据根>/computer_use/cli_snapshots/<session_key 的 sha1>.json`。
快照含窗口标题/控件名/值，属用户桌面内容，故与既有请求归档同域（数据根），
文件权限尽量收 600；按 7 天保留期 + 最多 64 份做 best-effort 清理。
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Optional

from neurova.core.logger import get_logger

logger = get_logger(__name__)

RETENTION_SECONDS = 7 * 24 * 3600
MAX_SNAPSHOT_FILES = 64


def _storeDir() -> Path:
    from neurova.core.data_root import get_data_root

    return Path(get_data_root()) / "computer_use" / "cli_snapshots"


def _sessionPath(sessionKey: str) -> Path:
    # 会话键 → 文件名的稳定标识：用 sha256（非安全派生语义也统一到强哈希，
    # CodeQL py/weak-sensitive-data-hashing 不再有争议入口）。存量 sha1 文件按
    # RETENTION_SECONDS 自然过期清理，不做别名兼容（快照是增强面，可重建）。
    digest = hashlib.sha256(sessionKey.encode("utf-8")).hexdigest()
    return _storeDir() / f"{digest}.json"


def saveSession(payload: Dict[str, Any]) -> Optional[Path]:
    """原子写入一份快照；失败不抛（CLI 快照是增强面，不毁主流程）。"""
    if not isinstance(payload, dict) or not payload.get("session_key"):
        return None
    sessionKey = str(payload["session_key"])
    path = _sessionPath(sessionKey)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        text = json.dumps(payload, ensure_ascii=False, default=str)
        with open(temp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass  # Windows 权限位语义有限；收不上不阻断
        _prune(path.parent)
        return path
    except Exception as e:  # noqa: BLE001 - 快照写失败只降级为"下次需重快照"
        logger.warning("CLI 快照写入失败（%s）: %s", sessionKey, e)
        return None


def loadSession(sessionKey: str) -> Optional[Dict[str, Any]]:
    """读回指定键的快照；缺失/损坏/键不符一律 None（调用方按无快照处置）。"""
    path = _sessionPath(sessionKey)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except Exception as e:  # noqa: BLE001
        logger.warning("CLI 快照读取失败（%s）: %s", sessionKey, e)
        return None
    if not isinstance(data, dict) or str(data.get("session_key")) != sessionKey:
        return None
    return data


def loadLatestSession() -> Optional[Dict[str, Any]]:
    """读最近写入的一份快照（无 window_title/surface_hwnd 时的兜底）。

    对应 README 记载的流程：先 `dom-snapshot --window-title X`，再直接
    `click-element --index N`（不带窗口参数）。损坏文件跳过继续找。
    """
    root = _storeDir()
    try:
        files = sorted(
            (p for p in root.glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    now = time.time()
    for path in files:
        try:
            if (now - path.stat().st_mtime) > RETENTION_SECONDS:
                continue  # 过期快照不参与"最近一份"兜底（等下次 save 回收）
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception:  # noqa: BLE001 - 单份损坏不挡其余
            continue
        if isinstance(data, dict) and data.get("session_key"):
            return data
    return None


def clearSession(sessionKey: str) -> None:
    """快照失败/窗口已关时清掉旧文件，避免下一条命令拿旧事实重放。"""
    if not sessionKey:
        return
    try:
        _sessionPath(sessionKey).unlink()
    except FileNotFoundError:
        pass
    except OSError as e:  # noqa: BLE001
        logger.debug("CLI 快照清理失败（%s）: %s", sessionKey, e)


def _prune(root: Path) -> None:
    """按保留期 + 文件数上限清理旧快照（best-effort）。"""
    try:
        files = sorted(
            (p for p in root.glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    now = time.time()
    for idx, path in enumerate(files):
        try:
            expired = (now - path.stat().st_mtime) > RETENTION_SECONDS
        except OSError:
            continue
        if expired or idx >= MAX_SNAPSHOT_FILES:
            try:
                path.unlink()
            except OSError:
                pass
