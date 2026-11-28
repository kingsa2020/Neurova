# -*- coding: utf-8 -*-
"""MemoryManager 存储与第四阶段 façade 职责的真实链路活验。

覆盖真 app lifespan、JWT、HTTP 写读、正文库 schema/FTS、持久化计数、召回记账、
分类、内容更新、软删恢复、温度晋升、跨实例 reload 与存储方法运行时归属；
同时核对 ERROR 日志和真实数据目录指纹。

跑法（仓库根）：

    PYTHONPATH="$(git rev-parse --show-toplevel)" .venv/Scripts/python.exe -m tests.manual.managerStorageMixinLive
"""

from __future__ import annotations

import hashlib
import gc
import json
import logging
import os
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parents[2]
USER_ID = "manager-storage-live-user"
CONTENT = "MemoryManager 存储拆分活验：中文全文与持久化链路保持可用"
UPDATED_CONTENT = "MemoryManager 第三阶段活验：更新后的正文与召回索引同步"
CLASSIFIED_CONTENT = "第三阶段分类写入活验：我记得用户偏好使用深色界面"
SEARCH_TERM = "存储拆分"
UPDATED_SEARCH_TERM = "召回索引同步"
EXTERNAL_USER = "manager-storage-external-user"
COST_DB_ENV = "NEUROVA_LLM_COST_DB"
COST_TRACKING_ENV = "NEUROVA_COST_TRACKING"

failures: list[str] = []
readings: dict = {}


class ErrorCollector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(self.format(record))


def _restoreIsolationEnv(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _dataFingerprints() -> dict[str, str]:
    shots: dict[str, str] = {}
    for root in (REPO / "data", REPO / "agent_workspaces"):
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                shots[str(path.relative_to(REPO))] = _md5(path)
    return shots


def _envRootFingerprints(
    values: dict[str, str | None], keys: tuple[str, ...]
) -> dict[str, str]:
    shots: dict[str, str] = {}
    for key in keys:
        raw = values.get(key)
        if not raw:
            continue
        root = Path(raw)
        if root.is_file():
            shots[f"{key}:{root}"] = _md5(root)
            continue
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file():
                shots[f"{key}:{path}"] = _md5(path)
    return shots


def _request(client, method: str, path: str, *, headers: dict, **kwargs) -> dict:
    response = client.request(method, path, headers=headers, **kwargs)
    readings[path] = {"status": response.status_code}
    if response.status_code >= 300:
        failures.append("%s %s 返回 %s：%s" % (
            method, path, response.status_code, response.text[:240],
        ))
        return {}
    try:
        payload = response.json()
    except ValueError:
        failures.append("%s %s 返回的不是 JSON" % (method, path))
        return {}
    if payload.get("code") != 0:
        failures.append("%s %s 业务码非 0：%s" % (method, path, payload))
    return payload.get("data") or {}


def _bodySchema(dbPath: Path) -> dict:
    con = sqlite3.connect(str(dbPath))
    try:
        names = {row[0] for row in con.execute("SELECT name FROM sqlite_master")}
        version = con.execute("PRAGMA user_version").fetchone()[0]
    finally:
        con.close()
    return {
        "user_version": version,
        "fts": "memories_fts" in names,
        "triggers": sorted(name for name in names if name in {
            "memories_ai", "memories_ad", "memories_au",
        }),
    }


def _accessCount(dbPath: Path, rowId: str) -> int:
    con = sqlite3.connect(str(dbPath))
    try:
        row = con.execute(
            "SELECT access_count FROM memories WHERE id = ?", (rowId,),
        ).fetchone()
        return int(row[0]) if row else -1
    finally:
        con.close()


def main() -> int:
    before = _dataFingerprints()
    from tests.manual._liveVerifyIsolation import (
        AGENT_WORKSPACES_ENV,
        DATA_ROOT_ENV,
        isolatedAgentWorkspaces,
        isolatedDataRoot,
    )

    savedIsolationEnv = {
        DATA_ROOT_ENV: os.environ.get(DATA_ROOT_ENV),
        AGENT_WORKSPACES_ENV: os.environ.get(AGENT_WORKSPACES_ENV),
        COST_DB_ENV: os.environ.get(COST_DB_ENV),
        COST_TRACKING_ENV: os.environ.get(COST_TRACKING_ENV),
    }
    isolationKeys = (DATA_ROOT_ENV, AGENT_WORKSPACES_ENV, COST_DB_ENV)
    isolatedRoots: list[Path] = []
    externalBefore = _envRootFingerprints(savedIsolationEnv, isolationKeys)
    try:
        os.environ.pop(DATA_ROOT_ENV, None)
        os.environ.pop(AGENT_WORKSPACES_ENV, None)
        os.environ.pop(COST_DB_ENV, None)
        os.environ.pop(COST_TRACKING_ENV, None)
        dataRoot = isolatedDataRoot(prefix="neurovaManagerStorage")
        workspaceRoot = isolatedAgentWorkspaces(prefix="neurovaManagerStorage")
        isolatedRoots.extend((dataRoot, workspaceRoot))
        os.environ[COST_DB_ENV] = str(dataRoot / "llm-cost.db")
        os.environ[COST_TRACKING_ENV] = "off"
        (dataRoot / "shared_config.json").write_text(json.dumps({
            "version": "1.0",
            "llm_providers": [],
            "mcp_servers": [],
            "settings": {},
        }, ensure_ascii=False), encoding="utf-8")
        readings["isolated_data_root"] = str(dataRoot)
        readings["isolated_workspace_root"] = str(workspaceRoot)
        readings["isolated_cost_db"] = os.environ[COST_DB_ENV]
        collector = ErrorCollector()
        rootLogger = logging.getLogger()
        rootLogger.addHandler(collector)
    except BaseException:
        for root in isolatedRoots:
            shutil.rmtree(root, ignore_errors=True)
        _restoreIsolationEnv(savedIsolationEnv)
        raise
    manager = None
    try:
        from fastapi.testclient import TestClient

        from neurova.api.app import create_app, get_app_state
        from neurova.api.auth import create_access_token
        from neurova.cognitive_layers.memory_layer.manager import MemoryManager, get_memory_manager

        with TestClient(create_app()) as client:
            token = create_access_token({
                "sub": USER_ID,
                "user_id": USER_ID,
                "username": USER_ID,
                "neuser_id": USER_ID,
                "role": "user",
            })
            headers = {"Authorization": "Bearer " + token}
            state = get_app_state()
            agent = state.get_agent("default") if state else None
            manager = getattr(agent, "memory_manager", None)
            if not isinstance(manager, MemoryManager):
                failures.append("真 lifespan 未提供 default agent 的 MemoryManager")
                raise RuntimeError("真 lifespan 未提供 default agent 的 MemoryManager")

            expectedOwners = {
                "neurova.cognitive_layers.memory_layer.manager_storage": [
                    "_init_persistence_db", "searchMemoriesFulltext", "reload_memories",
                    "persist_memory_batch", "creditRecallHits",
                ],
                "neurova.cognitive_layers.memory_layer.manager_ingest": [
                    "remember", "update_memory", "classify_and_remember",
                    "_applyContentChange", "import_memories",
                ],
                "neurova.cognitive_layers.memory_layer.manager_recall": [
                    "recall", "_semantic_recall", "get_memory", "get_memories",
                    "register_runtime_vector_store",
                ],
                "neurova.cognitive_layers.memory_layer.manager_lifecycle": [
                    "forget", "run_decay_cycle", "run_promotion_cycle",
                    "archive_memory", "recover_from_archive", "close",
                ],
                "neurova.cognitive_layers.memory_layer.manager_scope": [
                    "memoryScope", "request_scope", "isOwnedByRequestScope",
                ],
                "neurova.cognitive_layers.memory_layer.manager_stats": [
                    "stats", "get_stats", "get_full_stats",
                ],
                "neurova.cognitive_layers.memory_layer.manager_runtime": [
                    "_publishMemoryEvent", "_memoryBusHandlerCount", "agent_id",
                ],
            }
            readings["method_owners"] = {}
            for names in expectedOwners.values():
                for name in names:
                    attribute = getattr(type(manager), name)
                    readings["method_owners"][name] = (
                        attribute.fget.__module__
                        if isinstance(attribute, property)
                        else attribute.__module__
                    )
            for expectedModule, names in expectedOwners.items():
                for name in names:
                    if readings["method_owners"][name] != expectedModule:
                        failures.append("运行时方法归属漂移：%s 应归 %s" % (name, expectedModule))

            bodyPath = Path(manager.persistenceDbPath() or "")
            readings["body_db"] = str(bodyPath)
            if not bodyPath.exists() or dataRoot not in bodyPath.parents:
                failures.append("正文库不存在或未落在隔离数据根下：%s" % bodyPath)
                raise RuntimeError("正文库不存在或未落在隔离数据根下")
            schema = _bodySchema(bodyPath)
            readings["body_schema"] = schema
            if schema["user_version"] < 7 or not schema["fts"] or len(schema["triggers"]) != 3:
                failures.append("正文库迁移版本、FTS 影子表或三条触发器不齐")

            rowsBefore = manager.bodyMemoryCount()
            written = _request(
                client, "POST", "/api/v1/memory", headers=headers,
                json={"content": CONTENT, "auto_classify": False},
            )
            memoryId = written.get("memory_id")
            readings["memory_id"] = memoryId
            rowsAfter = manager.bodyMemoryCount()
            readings["body_rows_before_after"] = [rowsBefore, rowsAfter]
            if not memoryId or rowsAfter <= rowsBefore:
                failures.append("HTTP 写入后正文库行数没有增长")

            found = _request(
                client, "GET", "/api/v1/memory", headers=headers,
                params={"query": SEARCH_TERM, "limit": 20},
            )
            readings["http_search_count"] = found.get("count", -1)
            if found.get("count", 0) < 1:
                failures.append("HTTP 全文召回没有读到本轮写入")

            stats = _request(client, "GET", "/api/v1/memory/stats", headers=headers)
            readings["stage4_stats"] = {
                key: stats.get(key) for key in (
                    "total_memories", "remember_count", "recall_count",
                    "bus_events", "bus_handlers",
                )
            }
            if stats.get("total_memories", 0) < 1 or stats.get("bus_events", 0) < 1:
                failures.append("统计读面没有读到本轮写入与共享总线发射计数")
            with manager.request_scope(USER_ID, USER_ID):
                readings["stage4_scope"] = manager.memoryScope()
                if readings["stage4_scope"] != (USER_ID, USER_ID):
                    failures.append("请求作用域没有返回当前 HTTP 身份的两层 scope")

            externalToken = create_access_token({
                "sub": EXTERNAL_USER,
                "user_id": EXTERNAL_USER,
                "username": EXTERNAL_USER,
                "neuser_id": EXTERNAL_USER,
                "role": "user",
            })
            externalHeaders = {"Authorization": "Bearer " + externalToken}
            externalFound = _request(
                client, "GET", "/api/v1/memory", headers=externalHeaders,
                params={"query": SEARCH_TERM, "limit": 20},
            )
            readings["external_scope_disclosure"] = [
                {"id": row.get("id"), "owned": row.get("owned")}
                for row in externalFound.get("memories", [])
                if row.get("id") == memoryId
            ]
            if readings["external_scope_disclosure"] != [{"id": memoryId, "owned": False}]:
                failures.append("agent_wide HTTP 列表没有把他人行标为 owned=false")

            with manager.request_scope(USER_ID, USER_ID):
                fulltextHits = manager.searchMemoriesFulltext(SEARCH_TERM, limit=10)
                readings["fulltext_ids"] = [mem.id for mem in fulltextHits]
                if memoryId not in readings["fulltext_ids"]:
                    failures.append("正文全文读路没有召回本轮写入")
                beforeCredit = _accessCount(bodyPath, memoryId)
                credited = manager.creditRecallHits([memoryId])
                afterCredit = _accessCount(bodyPath, memoryId)
                readings["recall_credit"] = {
                    "before": beforeCredit, "credited": credited, "after": afterCredit,
                }
                if credited != 1 or afterCredit != beforeCredit + 1:
                    failures.append("真实召回记账没有精确增加一次 access_count")

            classified = _request(
                client, "POST", "/api/v1/memory/classify", headers=headers,
                json={"content": CLASSIFIED_CONTENT},
            )
            readings["classification"] = {
                key: classified.get(key) for key in ("category", "type", "perspective", "confidence")
            }
            if not all(isinstance(classified.get(key), str) for key in ("category", "type", "perspective")):
                failures.append("真实分类端点没有返回字符串分类维度")

            classifiedWrite = _request(
                client, "POST", "/api/v1/memory/classify-and-remember", headers=headers,
                json={"content": CLASSIFIED_CONTENT},
            )
            classifiedId = classifiedWrite.get("memory_id")
            readings["classified_memory_id"] = classifiedId
            if not classifiedId:
                failures.append("分类并写入端点没有返回 memory_id")

            updated = _request(
                client, "PUT", "/api/v1/memory/%s" % memoryId, headers=headers,
                json={"content": UPDATED_CONTENT, "temperature": 85.0},
            )
            readings["updated_content"] = updated.get("content")
            if updated.get("content") != UPDATED_CONTENT:
                failures.append("HTTP 更新没有写回新正文")

            updatedFound = _request(
                client, "GET", "/api/v1/memory", headers=headers,
                params={"query": UPDATED_SEARCH_TERM, "limit": 20},
            )
            readings["updated_search_ids"] = [
                row.get("id") for row in updatedFound.get("memories", [])
            ]
            if memoryId not in readings["updated_search_ids"]:
                failures.append("内容更新后召回索引没有命中本轮记忆")

            with manager.request_scope(USER_ID, USER_ID):
                if not manager.archive_memory(memoryId):
                    failures.append("真实归档操作失败")
                archivedIds = [row.get("id") for row in manager.get_archived_memories(limit=100)]
                readings["archived_ids"] = archivedIds
                if memoryId not in archivedIds:
                    failures.append("归档后归档读面没有枚举本轮记忆")
                if not manager.recover_from_archive(memoryId):
                    failures.append("真实归档恢复操作失败")
                recovered = manager.get_memory(memoryId)
                if not recovered or recovered.get("lifecycle_stage") != "active":
                    failures.append("归档恢复后没有回到 active 阶段")

                decayed = manager.run_decay_cycle(max_memories=100)
                promoted = [manager.run_promotion_cycle(max_memories=100) for _ in range(3)]
                readings["decay_processed"] = decayed
                readings["promotion_processed"] = promoted
                crystallized = manager.get_memory(memoryId)
                if decayed < 1 or promoted[-1] < 1:
                    failures.append("真实衰减或晋升周期没有处理本轮记忆")
                if not crystallized or crystallized.get("lifecycle_stage") != "crystallized":
                    failures.append("连续晋升后没有到达 crystallized 阶段")
                compression = manager.compress_low_value_memories(dry_run=True, limit=20)
                readings["compression_dry_run"] = {
                    key: compression.get(key) for key in ("dry_run", "candidates", "merged_count")
                }
                if compression.get("dry_run") is not True:
                    failures.append("压缩 dry-run 没有保持只读语义")

            if classifiedId:
                _request(
                    client, "DELETE", "/api/v1/memory/%s" % classifiedId, headers=headers,
                )
                with manager.request_scope(USER_ID, USER_ID):
                    deletedIds = [row.get("id") for row in manager.get_deleted_memories(limit=100)]
                    readings["deleted_ids"] = deletedIds
                    if classifiedId not in deletedIds:
                        failures.append("HTTP 软删后删除读面没有枚举本轮记忆")
                    if not manager.recover_from_delete(classifiedId):
                        failures.append("真实软删恢复操作失败")
                    restored = manager.get_memory(classifiedId)
                    if not restored or restored.get("lifecycle_stage") != "active":
                        failures.append("软删恢复后没有回到 active 阶段")

            registryDb = workspaceRoot / "stage4-registry" / "memory.db"
            registryFirst = get_memory_manager(
                "stage4_probe", USER_ID, db_path=str(registryDb), neuser_id=USER_ID,
            )
            registrySame = get_memory_manager(
                "stage4_probe", USER_ID, db_path=str(registryDb), neuser_id=USER_ID,
            )
            registryOther = get_memory_manager(
                "stage4_probe", EXTERNAL_USER, db_path=str(registryDb), neuser_id=EXTERNAL_USER,
            )
            try:
                with registryFirst.request_scope(USER_ID, USER_ID):
                    registryMemoryId = registryFirst.remember(
                        "第四阶段注册表活验：同作用域复用且跨用户隔离",
                        auto_classify=False,
                        auto_analyze_emotion=False,
                    )
                readings["stage4_registry"] = {
                    "factory_module": get_memory_manager.__module__,
                    "same_scope_reused": registryFirst is registrySame,
                    "different_scope_isolated": registryFirst is not registryOther,
                    "owner_total": registryFirst.get_stats()["total_memories"],
                    "external_total": registryOther.get_stats()["total_memories"],
                    "memory_id": registryMemoryId,
                }
                if registryFirst is not registrySame or registryFirst is registryOther:
                    failures.append("作用域注册表没有保持同作用域复用、跨作用域隔离")
                if readings["stage4_registry"]["owner_total"] != 1:
                    failures.append("注册表 owner 作用域统计没有精确读到本轮写入")
                if readings["stage4_registry"]["external_total"] != 0:
                    failures.append("注册表外部作用域统计读到了 owner 数据")
            finally:
                registryFirst.close()
                registryOther.close()

            external = MemoryManager(
                db_path=manager._db_path,
                agent_id="default",
                neuser_id=EXTERNAL_USER,
                user_id=EXTERNAL_USER,
                enable_buffer=False,
            )
            try:
                externalId = external.add_memory("跨实例 reload 探针：另一个 MemoryManager 写入正文库")
            finally:
                external.close()
            reloaded = manager.reload_memories()
            readings["reload"] = reloaded
            with manager.request_scope(EXTERNAL_USER, EXTERNAL_USER):
                externalBody = manager.bodyMemoryById(externalId)
            readings["reloaded_external_id"] = externalBody.id if externalBody else None
            if reloaded.get("reloaded", 0) < 1 or externalBody is None:
                failures.append("reload_memories 没有并入另一实例写入的正文行")
            readings["iter_body_count"] = len(manager.iterBodyMemories(limit=100))
            if readings["iter_body_count"] < 2:
                failures.append("正文巡检读路没有枚举跨实例写入后的全部行")

    except BaseException as exc:
        failures.append("真实链路异常：%s: %s" % (type(exc).__name__, exc))
        readings["exception"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        try:
            if manager is not None:
                manager.close()
                readings["closed_state"] = {
                    "started": manager._started,
                    "persist_conn_closed": manager._persist_conn is None,
                }
                if manager._started or manager._persist_conn is not None:
                    failures.append("显式关闭后 MemoryManager 没有释放常驻连接")
            from neurova.core.connection_pool import close_all_pools
            from neurova.models.cost_rollup import reset_rollup_manager
            from neurova.models.cost_store import reset_llm_cost_store

            reset_rollup_manager()
            reset_llm_cost_store()
            close_all_pools()
            gc.collect()
        except BaseException as exc:
            failures.append("关闭 MemoryManager 异常：%s: %s" % (type(exc).__name__, exc))
            readings["close_exception"] = {"type": type(exc).__name__, "message": str(exc)}
        finally:
            rootLogger.removeHandler(collector)
            _restoreIsolationEnv(savedIsolationEnv)

    externalAfter = _envRootFingerprints(savedIsolationEnv, isolationKeys)
    externalChanged = sorted(
        key for key in set(externalBefore) | set(externalAfter)
        if externalBefore.get(key) != externalAfter.get(key)
    )
    readings["preset_isolation_roots_touched"] = externalChanged
    if externalChanged:
        failures.append("预置外部隔离根被本轮改写：%s" % externalChanged)

    readings["startup_and_request_errors"] = collector.messages
    if collector.messages:
        failures.append("真实链路产生 %d 条 ERROR 日志" % len(collector.messages))
    return _report(before, isolatedRoots)


def _report(before: dict[str, str], isolatedRoots: list[Path]) -> int:
    after = _dataFingerprints()
    changed = sorted(
        key for key in set(before) | set(after) if before.get(key) != after.get(key)
    )
    readings["repo_data_touched"] = changed
    if changed:
        failures.append("仓内真实数据目录被本轮改写：%s" % changed)
    cleanupErrors: list[str] = []

    def recordCleanupError(function, path, excInfo) -> None:
        cleanupErrors.append("%s: %s" % (path, excInfo[1]))

    for root in dict.fromkeys(isolatedRoots):
        if root.exists():
            shutil.rmtree(root, onerror=recordCleanupError)
    readings["isolated_cleanup_errors"] = cleanupErrors
    print(json.dumps({
        "ok": not failures,
        "failures": failures,
        "readings": readings,
    }, ensure_ascii=False, indent=2))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
