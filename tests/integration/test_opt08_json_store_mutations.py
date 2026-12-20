# -*- coding: utf-8 -*-
"""JSON 业务写路径：路径锁必须覆盖读—改—写，而不只覆盖最终 replace。"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from neurova.core.atomic_io import path_lock


def _invoke(module, kind):
    if kind == "teams":
        from neurova.api.endpoints.teams_api import TeamCreate

        return module.create_team(TeamCreate(name="团队"), {"user_id": "u1", "role": "user"})
    if kind == "tasks":
        from neurova.api.endpoints.tasks_api import TaskCreate

        return module.create_task(
            "board-1",
            TaskCreate(title="任务"),
            {"user_id": "u1", "role": "user", "tenant_id": "default"},
        )
    if kind == "sharing":
        return module.enable_sharing()
    if kind == "logs":
        from neurova.api.endpoints.logs_api import LogCreate

        return module.create_log(LogCreate(title="日志"), {"user_id": "u1", "role": "user"})
    raise AssertionError(kind)


@pytest.mark.parametrize(
    "moduleName,kind",
    [
        ("neurova.api.endpoints.teams_api", "teams"),
        ("neurova.api.endpoints.tasks_api", "tasks"),
        ("neurova.api.endpoints.channel_sharing", "sharing"),
        ("neurova.api.endpoints.logs_api", "logs"),
    ],
)
def test_json_mutation_lock_covers_read_modify_write(moduleName, kind, tmp_path, monkeypatch):
    import importlib

    module = importlib.import_module(moduleName)
    monkeypatch.setattr(module, "_STORE_FILE", tmp_path / f"{kind}.json")
    if kind == "teams":
        module._teams_store.clear()
    elif kind == "tasks":
        module._boards_store.clear()
        module._tasks_store.clear()
        module._boards_store["board-1"] = {
            "id": "board-1", "name": "看板", "owner_user_id": "u1",
        }
    elif kind == "sharing":
        module._sharing_config.clear()
        module._sharing_config.update(module._DEFAULT_CONFIG)
    else:
        module._logs_store.clear()

    reachedSave = threading.Event()
    realSave = module._save_store

    def observedSave(*args, **kwargs):
        reachedSave.set()
        return realSave(*args, **kwargs)

    monkeypatch.setattr(module, "_save_store", observedSave)
    with ThreadPoolExecutor(max_workers=1) as pool:
        # 外层先持有同一路径锁：正确的业务边界应在任何内存改动前阻塞。
        with path_lock(module._STORE_FILE):
            future = pool.submit(lambda: asyncio.run(_invoke(module, kind)))
            reachedSave.wait(timeout=0.2)
            assert not reachedSave.is_set(), f"{kind} 在路径锁外先改了内存，只剩 save 被锁住"
        future.result(timeout=5)
    assert module._STORE_FILE.exists()
