"""远程数据源增量同步。

报告落点（§7 #9/#10）。把
"每次实时搜索、只回标题"的检索代理型远程库，升级为**可同步落库**：飞书
知识空间文档正文经 docx raw_content 拉取后落进本地知识仓库
（knowledge_id = feishu_<obj_token> 稳定映射），检索走本地分片索引。


1. 游标 = 完整可续传快照 {obj_token: edit_sig}（不是 delta），持久化在
   远程配置的 settings._sync.cursor——重启/下轮同步直接续跑；
2. **拉取失败不推进游标**：单文档正文获取失败时保留旧 sig（新文档则本轮
   不写入游标）→ 下轮必然重试，不会因瞬时故障把节点永久跳过；
3. **清单残缺抑制删除检测**：list_space_nodes 返回 partial=True 时绝不
   执行"游标有、清单无 → 删"的收敛（防把没列全误判成已删除），且未被
   本轮清单覆盖的游标项原样保留（残缺清单不得清游标）；
4. 并发互斥（#10）：同一 config 的同步一次只允许一路（非阻塞锁，第二路
   立即 SyncBusyError）——对齐 HasRunningSync；Neurova 单进程用 threading
 即可；
5. **大批量删除 fail-safe**：完整清单下，若本轮将删除的既有 key 同时
   超过 10 条与 75%，拒绝删除（failed_safe=true，游标保留待删项）；
   force=True 显式放行；
6. **内容指纹幂等**：标题+正文 canonical JSON 的 SHA-256 未变且本地
   正文一致时记 unchanged，不重写条目（避免 sig 抖动制造 revision）；
7. **stale 防回写**：源时间（飞书 obj_edit_time 数值串，秒/毫秒均可）
   早于已存源时间时不覆盖本地条目，只把旧 sig 记为已见，后续更新 sig
   才覆盖。

错误方向纪律：同步失败/残缺只影响"这一轮没同步完"，绝不静默破坏
已有本地数据（不删、不清游标、不落半截）。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import threading
import time
import asyncio
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple

from neurova.core.logger import get_logger

logger = get_logger(__name__)

# 当前仅 docx/doc 有 raw_content 正文端点；sheet/bitable 等跳过（不建条目、
# 也不进游标——下轮仍按新对象处理，接入表格解析后自然收敛）
SUPPORTED_DOC_TYPES = {"docx", "doc"}

# UO-1 删除阈值闸：完整清单下删除量同时越过绝对下限与占比上限才拒绝；
# force=True 显式放行。口径单源在本文件，不在调度/端点各写一份。
FAIL_SAFE_MIN_DROP = 10
FAIL_SAFE_DROP_SHARE = 0.75

# config_id → 同步互斥锁
_ACTIVE_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


class SyncBusyError(RuntimeError):
    """同一数据源已有同步在执行（并发互斥，立即失败不排队）。"""


def deletionRefused(drop: int, known: int, force: bool = False) -> bool:
    """删除阈值闸（纯函数）：drop/known 都是既有同步 key 计数。

    force 显式放行；否则必须**同时**满足 drop > 10 且 drop > 75% * known
    才拒绝（与参照机制的保守线同构：比例高但量小、或量大但比例低都不拦）。
    """
    if force:
        return False
    return int(drop) > FAIL_SAFE_MIN_DROP and int(drop) > FAIL_SAFE_DROP_SHARE * int(known)


def contentDigest(title: Any, content: Any) -> str:
    """同步内容指纹：标题+正文 canonical JSON 的 SHA-256（幂等判定用）。"""
    payload = json.dumps(
        {"title": str(title or ""), "content": str(content or "")},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sourceTimeSeconds(value: Any) -> Optional[float]:
    """飞书 obj_edit_time 形态的源时间 → 可比 epoch 秒。

    飞书节点时间可能是秒或毫秒的数值/数值串（>1e12 视作毫秒归一）；不可考
    一律 None（调用方不据此做 stale 判定，不猜）。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    if number <= 0:
        return None
    if number > 1e12:
        number = number / 1000.0
    return number


@contextmanager
def config_sync_lock(config_id: str):
    """非阻塞占用该 config 的同步通道；被占 → SyncBusyError（不排队堆任务）。"""
    with _LOCKS_GUARD:
        lock = _ACTIVE_LOCKS.setdefault(str(config_id), threading.Lock())
    if not lock.acquire(blocking=False):
        raise SyncBusyError("数据源 %s 的同步已在进行中" % config_id)
    try:
        yield
    finally:
        lock.release()


def _plan_upserts(
    nodes: List[Dict[str, Any]], cursor: Dict[str, str]
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str], Dict[str, str], List[str]]:
    """纯函数游标计划（可测）。返回 (listed_docs, skipped_sig, initial_new_cursor, skipped_types)。

    - listed_docs：需要（重）拉正文的 docx/doc 节点（id → 节点）；
    - skipped_sig：sig 未变的已知文档 id → sig（直接结转游标）；
    - initial_new_cursor：失败不推进的基线（含 skipped_sig）；
    - unsupported 计数由调用方统计。
    """
    listed: Dict[str, Dict[str, Any]] = {}
    skipped: Dict[str, str] = {}
    unsupported: List[str] = []
    for n in nodes:
        nid = str(n.get("id") or "")
        if not nid:
            continue
        if str(n.get("obj_type") or "") not in SUPPORTED_DOC_TYPES:
            unsupported.append(nid)
            continue
        if cursor.get(nid) == n.get("sig"):
            skipped[nid] = str(n.get("sig") or "")
        else:
            listed[nid] = n
    return listed, skipped, dict(skipped), unsupported


async def run_feishu_sync(
    adapter: Any,
    repo: Any,
    storage: Any,
    config_id: str,
    user_id: str,
    agent_id: str = "default",
    space_id: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    """一轮飞书空间增量同步。

    返回统计 {upserted, unchanged, stale, skipped, skipped_type, failed, deleted,
    partial, failed_safe, planned_deletions, forced}。

    adapter 需具备 list_space_nodes/fetch_doc_content（FeishuKBAdapter）；
    storage 需 get_config_by_id/update_config（KnowledgeStorage）。
    """
    with config_sync_lock(config_id):
        cfg = storage.get_config_by_id(config_id) or {}
        settings = dict(cfg.get("settings") or {})
        sid = str(space_id or settings.get("space_id") or getattr(adapter, "space_id", "") or "")
        if not sid:
            raise ValueError("飞书同步需要 space_id（配置 settings.space_id）")

        sync_state = dict(settings.get("_sync") or {})
        cursor: Dict[str, str] = dict(sync_state.get("cursor") or {})
        content_hashes: Dict[str, str] = dict(sync_state.get("content_hashes") or {})
        source_times: Dict[str, float] = {}
        for key, value in (sync_state.get("source_times") or {}).items():
            parsed = sourceTimeSeconds(value)
            if parsed is not None:
                source_times[str(key)] = parsed

        listing = await adapter.list_space_nodes(sid)
        nodes = listing.get("nodes") or []
        partial = bool(listing.get("partial"))

        listed_docs, skipped_sig, new_cursor, unsupported = _plan_upserts(nodes, cursor)
        stats = {
            "upserted": 0,
            "unchanged": 0,
            "stale": 0,
            "skipped": len(skipped_sig),
            "skipped_type": len(unsupported),
            "failed": 0,
            "deleted": 0,
            "partial": partial,
            "planned_deletions": 0,
            "failed_safe": False,
            "forced": bool(force),
        }

        for nid, node in listed_docs.items():
            kid = "feishu_%s" % nid
            title = str(node.get("title") or nid)
            sig = str(node.get("sig") or "")
            incoming_time = sourceTimeSeconds(sig)
            found = repo.find_item(kid)
            if found is not None:
                prior_time = source_times.get(nid)
                if prior_time is None:
                    prior_time = sourceTimeSeconds(cursor.get(nid))
                if (
                    incoming_time is not None
                    and prior_time is not None
                    and incoming_time < prior_time
                ):
                    # stale 防回写：旧于已存源时间的版本不覆盖本地；旧 sig 记为
                    # 已见，避免同 sig 反复拉取，后续更新 sig 才放行。
                    stats["stale"] += 1
                    new_cursor[nid] = sig
                    source_times[nid] = prior_time
                    logger.info(
                        "飞书同步跳过旧于已存版本的源时间: %s %s < %s",
                        nid, sig, prior_time,
                    )
                    continue
            try:
                content = await adapter.fetch_doc_content(nid)
            except Exception as e:  # noqa: BLE001
                logger.info("飞书同步拉取异常（不推进游标）: %s %s", nid, e)
                content = None
            if not content:
                # 失败不推进游标：旧值保留（新对象不写入）→ 下轮必重试
                if nid in cursor:
                    new_cursor[nid] = cursor[nid]
                stats["failed"] += 1
                continue
            digest = contentDigest(title, content)
            if (
                found is not None
                and content_hashes.get(nid) == digest
                and str(found[1].get("content") or "") == content
                and str(found[1].get("title") or "") == title
            ):
                # sig 变了但内容/标题没变：幂等跳过写入，只推进游标与源时间。
                stats["unchanged"] += 1
                new_cursor[nid] = sig
                if incoming_time is not None:
                    source_times[nid] = max(
                        source_times.get(nid, incoming_time), incoming_time
                    )
                continue
            if found is None:
                repo.create_knowledge(
                    agent_id=agent_id,
                    title=title,
                    content=content,
                    category="feishu",
                    source="feishu",
                    confidence=0.8,
                    knowledge_id=kid,
                    owner_user_id=str(user_id or "default"),
                    detect_conflict=False,
                )
            else:
                repo.update_knowledge(
                    found[0], kid, {"title": title, "content": content}
                )
            new_cursor[nid] = sig
            content_hashes[nid] = digest
            if incoming_time is not None:
                source_times[nid] = max(
                    source_times.get(nid, incoming_time), incoming_time
                )
            stats["upserted"] += 1

        # 本轮清单实际出现的文档 id（含不支持类型）——用于判断"消失"。
        seen_doc_ids = set(listed_docs) | set(skipped_sig) | set(unsupported)
        gone = [k for k in cursor if k not in seen_doc_ids]
        failed_safe = False

        if not partial and gone:
            known = len(cursor)
            planned = len(gone)
            stats["planned_deletions"] = planned
            if deletionRefused(drop=planned, known=known, force=bool(force)):
                # fail-safe：拒绝删除，游标保留待删项（下轮仍可见；force 才放行）。
                failed_safe = True
                stats["failed_safe"] = True
                for gone_id in gone:
                    new_cursor[gone_id] = cursor[gone_id]
                logger.warning(
                    "飞书同步删除触发 fail-safe（拒绝删除）: config=%s "
                    "drop=%d keys=%d（确需删除请显式 force）",
                    config_id, planned, known,
                )
            else:
                if force:
                    logger.warning(
                        "飞书同步按 force 执行大批量删除: config=%s drop=%d keys=%d",
                        config_id, planned, known,
                    )
                for gone_id in gone:
                    kid = "feishu_%s" % gone_id
                    found = repo.find_item(kid)
                    if found is not None:
                        repo.delete_knowledge(found[0], kid, deleted_by="feishu_sync")
                        stats["deleted"] += 1
                    content_hashes.pop(gone_id, None)
                    source_times.pop(gone_id, None)
        elif partial:
            # 残缺清单：不仅不删，未被本轮清单覆盖的游标项也必须原样保留，
            # 否则残缺一次就把未列出的文档从游标里抹掉（下轮永不收敛）。
            for kept_id, kept_sig in cursor.items():
                if kept_id not in seen_doc_ids:
                    new_cursor[kept_id] = kept_sig
            if cursor:
                logger.info("飞书同步清单残缺（partial），本轮跳过删除检测: config=%s", config_id)

        # 元数据与游标同寿命：只保留仍在游标里的 key，避免无界增长。
        keep_ids = set(new_cursor)
        content_hashes = {k: v for k, v in content_hashes.items() if k in keep_ids}
        source_times = {k: v for k, v in source_times.items() if k in keep_ids}

        settings["_sync"] = {
            "cursor": new_cursor,
            "content_hashes": content_hashes,
            "source_times": source_times,
            "last_sync": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "last_sync_ts": time.time(),
            "last_partial": partial,
            "last_failed_safe": failed_safe,
            "last_planned_deletions": int(stats["planned_deletions"]),
        }
        storage.update_config(config_id, settings=settings)
        logger.info("飞书同步完成: config=%s %s", config_id, stats)
        return stats


# ── P1#11③ 后台定时同步循环──────

from neurova.knowledge.storage import get_knowledge_storage  # noqa: E402


def _default_repo():
    from neurova.knowledge.repository import get_knowledge_repository

    return get_knowledge_repository()


def compute_due_configs(configs, now_ts: float) -> List[Dict[str, Any]]:
    """到期配置清单（纯函数，可测）：is_active 飞书配置且
    settings.sync_interval_minutes>0 且距 last_sync_ts 超过间隔。"""
    due: List[Dict[str, Any]] = []
    for cfg in configs or []:
        if str(cfg.get("source_type", "")) != "feishu" or not cfg.get("is_active"):
            continue
        st = cfg.get("settings") or {}
        try:
            interval = float(st.get("sync_interval_minutes") or 0)
        except (TypeError, ValueError):
            continue
        if interval <= 0:
            continue
        last = float((st.get("_sync") or {}).get("last_sync_ts") or 0.0)
        if now_ts - last >= interval * 60.0:
            due.append(cfg)
    return due


def _build_feishu_adapter(cfg: Dict[str, Any], storage) -> Any:
    from neurova.knowledge.adapters import FeishuKBAdapter

    settings = {k: v for k, v in (cfg.get("settings") or {}).items() if k != "_sync"}
    try:
        secret = storage.decrypt_api_key(str(cfg.get("id", "")))
    except Exception:  # noqa: BLE001
        secret = None
    if secret:
        settings.setdefault("app_secret", secret)
    return FeishuKBAdapter(settings)


async def tick_feishu_sync(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """一轮跨用户扫描：到期配置逐个同步（单配置故障不拖垮整轮）。"""
    storage = get_knowledge_storage()
    try:
        configs = storage.get_all_configs()
    except Exception as e:  # noqa: BLE001
        logger.warning("KB 定时同步读配置失败: %s", e)
        return []
    now_ts = now if now is not None else time.time()
    out: List[Dict[str, Any]] = []
    for cfg in compute_due_configs(configs, now_ts):
        cid = str(cfg.get("id", ""))
        uid = str(cfg.get("user_id") or "")
        try:
            adapter = _build_feishu_adapter(cfg, storage)
            stats = await run_feishu_sync(
                adapter, _default_repo(), storage, config_id=cid, user_id=uid
            )
            out.append({"config_id": cid, **stats})
        except SyncBusyError:
            continue  # 手动同步在跑——让路
        except Exception as e:  # noqa: BLE001
            logger.info("KB 定时同步单配置失败（下轮到点自然重试）: %s %s", cid, e)
    return out


async def run_feishu_sync_loop(poll_interval: float = 120.0) -> None:
    """app 启动装配的后台循环（fail-open，不阻断启动；间隔由各配置
    sync_interval_minutes 自定，未配置的永不触发）。"""
    logger.info("KB 定时同步循环已启动（poll=%ss）", poll_interval)
    while True:
        try:
            await tick_feishu_sync()
        except Exception:  # noqa: BLE001 - 循环不死
            logger.warning("KB 定时同步轮询异常（忽略续跑）", exc_info=True)
        await asyncio.sleep(poll_interval)
