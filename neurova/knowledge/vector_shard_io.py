# -*- coding: utf-8 -*-
"""向量分片 IO 原子件（AH-4a 抽取）：分片命名/读写/版本进位只有这一处实现。

抽件的因由：`KnowledgeVectorIndex` 与本体向量索引（AH-4a 独立薄壳）共有
"分片/版本/摘要"三件事。此前版本与摘要的实现整体住在 `vector_index.py`，
本体薄壳要么复制一份函数体（教义第 7 条明令禁止的第二份实现），要么共用。
本模块把 IO 原子件抽成纯函数，两个索引只剩编排逻辑各自独立：

- `shardPath`：分片文件命名单点。作用域经 `safeScopeName` 安全字符化——
  文件名不取原始值，`../` 一类作用域不产生越界路径；
- `loadShard`/`saveShard`：分片读写（`{"version": 1, "engine": …, "vectors": …}`）；
- `recordsDigest`：整份记录的规范化 JSON 摘要（不另列字段清单）；
- `revisionPathFor`/`readRevision`/`stampRevision`：分片旁的 `.revision` 小文件，
  `计数 指纹` 两段式——只认计数不够（两个进程都写 N+1 看不出来），
  任何真实内容变化必然换指纹。

`KnowledgeVectorIndex` 的 `_load_user/_save_user/stampRevision` 是这些纯函数的
调用方（缓存与 ANN 失效属编排逻辑，留在索引类里）；本体向量索引复用同一组函数。
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)


def safeScopeName(scope: str) -> str:
    """分片作用域的安全字符化：只留 `[A-Za-z0-9_-]`，其余一律换 `_`。

    路径穿越的两件武器（`/`、`\\`、`..` 的点）都不在保留集里，字符化后的
    作用域拼不出越界路径。全空退 `default`（调用方在更上游就应拒绝空作用域）。
    """
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", str(scope or ""))
    return cleaned or "default"


def shardPath(baseDir: Path, collection: str, scope: str) -> Path:
    """分片文件命名单点：`{collection}_{scope}.json`，scope 经安全字符化。"""
    return Path(baseDir) / ("%s_%s.json" % (str(collection or ""), safeScopeName(scope)))


def revisionPathFor(shard: Path) -> Path:
    """分片版本文件的命名单点：与分片同名，后缀换成 `.revision`。

    取向已裁为**读盘版本号**（§6-501）；mtime 那条被否——同秒两次改动 mtime 可以一样，
    时钟回拨还会把新判成旧。写的侧 `stampRevision`、读的侧 `readRevision` 共用这一个命名。
    """
    return shard.with_suffix(".revision")


def readRevision(shard: Path) -> Tuple[int, str]:
    """读回 `(计数, 内容指纹)`；读不出或形状不对一律返回 `(-1, "")`＝**不知道**。

    "不知道"不能当成"没变"：存量分片（这功能落地之前写的）旁边没有版本文件，
    把它读成相等就等于把旧缓存永久钉住——正病换个形态留下。
    """
    try:
        parts = revisionPathFor(shard).read_text(encoding="utf-8").split()
    except FileNotFoundError:
        return (-1, "")
    except Exception as e:  # noqa: BLE001 - 编码/权限一类的读失败要留名，但不猜内容
        logger.warning("知识向量分片版本读不出 %s: %s", shard, e)
        return (-1, "")
    if len(parts) != 2:
        return (-1, "")
    try:
        return (int(parts[0]), parts[1])
    except ValueError:
        return (-1, "")


def canonicalJsonBytes(records: Any) -> bytes:
    """规范化 JSON 字节（知识包/分片/摘要共用同一个序列化口径）。"""
    payload = json.dumps(records, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return payload.encode("utf-8")


def canonicalJsonDigest(records: Any) -> str:
    """规范化 JSON 的完整 256-bit SHA-256（知识包 contentDigest 等复用）。"""
    return hashlib.sha256(canonicalJsonBytes(records)).hexdigest()


def recordsDigest(records: Dict[str, Any]) -> str:
    """整份分片记录的指纹：规范化 JSON 取摘要，**不另列字段清单**。

    列字段清单就是第二份口径——记录里以后多一个键、忘了同步清单，
    就会把真变化读成"没变"（与 §6-473 把时间戳当正确性前提是同族的病）。
    """
    return canonicalJsonDigest(records)[:16]


def stampRevision(shard: Path, records: Dict[str, Any]) -> Optional[Tuple[int, str]]:
    """把这份记录的分片版本写在分片旁边的小文件里（内容没变就不进位）。

    返回落盘后的 `(计数, 指纹)`；版本文件写不进时返回 **None**——调用方不得把
    返回值登记成"我已读过这一版"，否则旧分片会被热缓存永久钉住。

    只认计数不够：两个进程都读到 N、都写 N+1，第二个进程的改动在计数上看不出来。
    所以版本是 `计数 指纹`——**任何真实内容变化必然换指纹**，与写者之间的调度无关；
    计数只用来让"看没看过这一版"这个比较保持单调可读。
    """
    digest = recordsDigest(records)
    count, previous = readRevision(shard)
    if count >= 0 and previous == digest:
        return (count, digest)
    newCount = count + 1 if count >= 0 else 0
    try:
        revisionPathFor(shard).write_text("%d %s" % (newCount, digest), encoding="utf-8")
    except Exception as e:  # noqa: BLE001 - 版本写不进≠数据写不进；如实报错，读侧按"不知道"兜
        logger.error("向量分片版本写入失败 %s: %s", shard, e)
        return None
    return (newCount, digest)


def loadShard(shard: Path) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """读回 `(records, engine_id)`；文件缺失/坏文件 → 记录回空并留名，不猜内容。

    engine_id 单独回传：索引用它判"引擎变更 → 整片重建"，不用再各自解一次 JSON。
    """
    if not shard.exists():
        return {}, ""
    try:
        data = json.loads(shard.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 - 坏分片回空，让索引按 desired 集自愈重建
        logger.warning("向量分片加载失败 %s: %s", shard, e)
        return {}, ""
    if not isinstance(data, dict) or not isinstance(data.get("vectors"), dict):
        return {}, ""
    return data["vectors"], str(data.get("engine", "") or "")


def saveShard(shard: Path, records: Dict[str, Any], engineId: str) -> bool:
    """分片落盘（不含版本进位）。返回 False＝没写进去，调用方不得进位版本。"""
    try:
        shard.write_text(
            json.dumps(
                {"version": 1, "engine": engineId, "vectors": records},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except Exception as e:  # noqa: BLE001
        logger.error("向量索引保存失败 %s: %s", shard, e)
        return False
    return True


def shardHealth(shard: Path) -> Tuple[int, str, str]:
    """健康读数原子件：`(记录数, engine_id, 错误)`——坏文件如实报错，不猜内容。

    `loadShard` 面向索引消费（坏文件回空让索引自愈重建）；这里面向健康读数，
    两者的差别必须留在返回值里，不能让读数面把"坏文件"读成"空索引"。
    """
    if not shard.exists():
        return 0, "", ""
    try:
        data = json.loads(shard.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        return 0, "", str(e)
    if not isinstance(data, dict):
        return 0, "", "shape:root-not-dict"
    vectors = data.get("vectors")
    if not isinstance(vectors, dict):
        return 0, str(data.get("engine", "") or ""), "shape:vectors-not-dict"
    return len(vectors), str(data.get("engine", "") or ""), ""
