# -*- coding: utf-8 -*-
"""插件远程源的注册表与取回咽喉（§6-390 票二乙，用户 2026-10-22 拍「开，复用市场链」）。

## 这一层只为三件事存在

1. **白名单在取回之前**：只认已注册源的域名；未注册 host、非 http(s) 协议、
   以及**重定向到别的 host**，一律在发出/接受字节之前拒（拒因是结构化标识）。
2. **取回即受预算约束**：单包上限与条目上限在解包那一步由 `security/safe_archive`
   执行；本模块只负责"把字节拿回来且不超过 MAX_PLUGIN_ZIP_BYTES"。上限数值不在这里
   另写一份——传参进 `safe_extract_zip(maxPayloadBytes=…)` 时取本模块常量。
3. **来源可追溯**：取回成功后把 `{url, host, bytes, fetched_at}` 交给调用方（安装链）
   用于审计与读数；这里不落安装状态（那是 `state.json` 的事，单点不重复）。

## 与市场侧那份的关系（教义第 7 条：不新造一套）

市场侧已有 `skills/market_sources._http_get`（域名白名单 + 超时）；插件侧**不 import 它**，
因为它的白名单来自"技能市场注册源表"，与插件源是两本不同的授权目录——共用代码会把
两张表混成一张。**共用的部分是机制与数值口径**：协议只认 http(s)、先判 host 再发请求、
重定向后再判一次 host、大小/条目上限沿用 `safe_archive` 的参数面。

## 存储

`<插件根>/sources.json`：`{"version": 1, "sources": [{"host": "...", "baseUrl": "..."}]}`。
写盘走 `core/atomic_io.atomic_write_text`，坏文件改名隔离并**响亮报**（不把"读不懂"读成
"没有任何源"——那会让所有远程安装静默变成 403，而没人知道为什么）。
"""

from __future__ import annotations

import ipaddress
import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

from neurova import http_fetch
from neurova.core.atomic_io import atomic_write_text, quarantine_corrupt_file
from neurova.core.logger import get_logger
from neurova.security.safe_fetch import SSRFBlockedError, assertHopAllowed

logger = get_logger(__name__)

#: 插件包单包上限（压缩字节数）。与技能市场那 10MB 不同源、也不同值：插件带前端资源，
#: 但"不同"要写在这里而不是散在调用点——两条通道各有自己的预算，不互相借用。
MAX_PLUGIN_ZIP_BYTES = 50 * 1024 * 1024
#: 解包条目上限（透传给 `safe_extract_zip(maxEntries=…)`）。
MAX_PLUGIN_ZIP_ENTRIES = 2000
#: 取回超时（秒）。
PLUGIN_FETCH_TIMEOUT_SECONDS = 30

SOURCE_FILE_NAME = "sources.json"
SOURCE_STORE_VERSION = 1

#: 结构化拒因（进 `plugin.py` 的 `_REASON_TO_STATUS` 闭集）。
REASON_SOURCE_NOT_ALLOWED = "plugin_source_not_allowed"
REASON_FETCH_FAILED = "plugin_fetch_failed"
REASON_FETCH_TOO_LARGE = "plugin_fetch_too_large"
REASON_ARCHIVE_UNSAFE = "plugin_archive_unsafe"


class PluginSourceError(Exception):
    """取回侧的具名失败：`reason` 是闭集标识，`detail` 给人读。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def sourcesPath(pluginRoot: Any) -> Path:
    return Path(pluginRoot) / SOURCE_FILE_NAME


def loadSources(pluginRoot: Any) -> List[Dict[str, str]]:
    """读注册源表；坏文件隔离并响亮报（返回空表，但日志里点名原因）。"""
    path = sourcesPath(pluginRoot)
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        quarantined = quarantine_corrupt_file(path)
        logger.error("插件源表无法解析，已隔离 %s：%s（本轮按空表起，原文件未覆盖）",
                     quarantined, e)
        return []
    if not isinstance(data, dict) or data.get("version") != SOURCE_STORE_VERSION:
        quarantined = quarantine_corrupt_file(path)
        logger.error("插件源表版本不认识（现值 %r，期望 %r），已隔离 %s——不做自动映射",
                     data.get("version") if isinstance(data, dict) else "<非映射>",
                     SOURCE_STORE_VERSION, quarantined)
        return []
    entries = data.get("sources")
    if not isinstance(entries, list):
        return []
    cleaned: List[Dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            logger.warning("跳过格式不合法的插件源条目：%r", entry)
            continue
        host = str(entry.get("host") or "").strip().lower()
        baseUrl = str(entry.get("baseUrl") or "").strip()
        if not host or not baseUrl:
            logger.warning("跳过缺 host/baseUrl 的插件源条目：%r", entry)
            continue
        cleaned.append({"host": host, "baseUrl": baseUrl})
    return cleaned


def saveSources(pluginRoot: Any, entries: List[Dict[str, str]]) -> bool:
    payload = {"version": SOURCE_STORE_VERSION, "sources": entries}
    try:
        atomic_write_text(sourcesPath(pluginRoot),
                          json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    except Exception as e:  # noqa: BLE001
        logger.error("插件源表写入失败：%s", e)
        return False


def _isPrivateOrLoopbackHost(host: str) -> bool:
    """主机是否私网/回环/链路本地/未指定等非公网面。

    字面 IP 与 localhost 在登记期就拒；域名经取回时逐跳 url_guard 解析拦截。
    """
    lowered = str(host or "").strip().lower().strip("[]")
    if not lowered or lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(lowered)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    return bool(
        ip.is_loopback or ip.is_private or ip.is_link_local
        or ip.is_unspecified or ip.is_reserved or ip.is_multicast
    )


def registerSource(pluginRoot: Any, host: str, baseUrl: str) -> bool:
    """登记一个源：host 与 baseUrl 的 host 必须一致（否则登记的是一张假名单）。"""
    host = str(host or "").strip().lower()
    baseUrl = str(baseUrl or "").strip()
    parsed = urlparse(baseUrl)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise PluginSourceError(REASON_SOURCE_NOT_ALLOWED,
                                "源地址必须是 http(s)：%r" % baseUrl)
    if parsed.hostname.lower() != host:
        raise PluginSourceError(REASON_SOURCE_NOT_ALLOWED,
                                "host 与 baseUrl 不一致：%r vs %r" % (host, parsed.hostname))
    if _isPrivateOrLoopbackHost(host):
        raise PluginSourceError(REASON_SOURCE_NOT_ALLOWED,
                                "插件源不得指向私网/回环/链路本地地址：%r" % host)
    entries = [e for e in loadSources(pluginRoot) if e["host"] != host]
    entries.append({"host": host, "baseUrl": baseUrl})
    entries.sort(key=lambda e: e["host"])
    return saveSources(pluginRoot, entries)


def removeSource(pluginRoot: Any, host: str) -> bool:
    host = str(host or "").strip().lower()
    entries = [e for e in loadSources(pluginRoot) if e["host"] != host]
    return saveSources(pluginRoot, entries)


def allowedHosts(pluginRoot: Any) -> List[str]:
    return sorted({e["host"] for e in loadSources(pluginRoot)})


def isAllowedSource(pluginRoot: Any, url: str) -> bool:
    """发请求**之前**的那道判：协议 + host 必须在已注册表里。"""
    try:
        parsed = urlparse(str(url or ""))
    except Exception:  # noqa: BLE001
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    return bool(host) and host in set(allowedHosts(pluginRoot))


def _requestOnce(
    url: str,
    *,
    headers: Dict[str, str],
    timeout: float,
    max_bytes: int,
    resolution: Any = None,
):
    """单跳请求原语（抽成模块函数便于测试注入）。"""
    return http_fetch.request_once(
        url,
        method="GET",
        headers=headers,
        timeout=timeout,
        max_bytes=max_bytes,
        resolution=resolution,
    )


def _validateFetchHop(pluginRoot: Any, url: str) -> Any:
    """每一跳请求前的双重门：已注册 host 白名单 + url_guard 公网校验/地址固定。"""
    if not isAllowedSource(pluginRoot, url):
        raise PluginSourceError(
            REASON_SOURCE_NOT_ALLOWED,
            "插件源未注册：%s（已注册：%s）"
            % (url, allowedHosts(pluginRoot) or "无"),
        )
    try:
        return assertHopAllowed(url)
    except (SSRFBlockedError, ValueError) as e:
        raise PluginSourceError(
            REASON_SOURCE_NOT_ALLOWED,
            "插件源地址未过出站安全校验：%s（%s）" % (url, e),
        )


def fetchArchive(pluginRoot: Any, url: str) -> Dict[str, Any]:
    """按白名单 + url_guard 逐跳校验取回一个插件包的字节。

    顺序是刻意的：**每一跳先判 host 白名单与出站安全（url_guard 解析并固定
    地址计划）→ 单跳请求不自动跟随 → 3xx Location 回到下一跳再判**；
    超过 `MAX_PLUGIN_ZIP_BYTES` 立即中止，不把超限字节读进内存。
    """
    headers = {"Accept": "*/*", "User-Agent": "Neurova-Plugin/1.0"}
    current = str(url)
    for hop in range(http_fetch.MAX_REDIRECT_HOPS + 1):
        resolution = _validateFetchHop(pluginRoot, current)
        try:
            hopResult = _requestOnce(
                current,
                headers=headers,
                timeout=PLUGIN_FETCH_TIMEOUT_SECONDS,
                max_bytes=MAX_PLUGIN_ZIP_BYTES,
                resolution=resolution,
            )
        except http_fetch.PayloadTooLargeError:
            raise PluginSourceError(
                REASON_FETCH_TOO_LARGE,
                "插件包超过单包上限 %s 字节：%s" % (MAX_PLUGIN_ZIP_BYTES, current),
            )
        except PluginSourceError:
            raise
        except Exception as e:  # noqa: BLE001
            raise PluginSourceError(
                REASON_FETCH_FAILED, "取回失败：%s（%s）" % (current, e))
        status = int(getattr(hopResult, "status", 0) or 0)
        location = getattr(hopResult, "location", None)
        if 300 <= status < 400 and location:
            if hop >= http_fetch.MAX_REDIRECT_HOPS:
                raise PluginSourceError(
                    REASON_FETCH_FAILED,
                    "插件源重定向超过 %s 跳：%s" % (http_fetch.MAX_REDIRECT_HOPS, url),
                )
            current = urljoin(current, str(location))
            continue
        if status != 200:
            raise PluginSourceError(REASON_FETCH_FAILED, "HTTP %s for %s" % (status, current))
        payload = hopResult.content
        return {
            "url": str(url),
            "host": (urlparse(str(url)).hostname or "").lower(),
            "bytes": payload,
            "size": len(payload),
            "fetched_at": time.time(),
        }
    raise PluginSourceError(
        REASON_FETCH_FAILED,
        "插件源重定向超过 %s 跳：%s" % (http_fetch.MAX_REDIRECT_HOPS, url),
    )


__all__ = [
    "MAX_PLUGIN_ZIP_BYTES",
    "MAX_PLUGIN_ZIP_ENTRIES",
    "PLUGIN_FETCH_TIMEOUT_SECONDS",
    "REASON_ARCHIVE_UNSAFE",
    "REASON_FETCH_FAILED",
    "REASON_FETCH_TOO_LARGE",
    "REASON_SOURCE_NOT_ALLOWED",
    "PluginSourceError",
    "allowedHosts",
    "fetchArchive",
    "isAllowedSource",
    "loadSources",
    "registerSource",
    "removeSource",
    "saveSources",
    "sourcesPath",
]
