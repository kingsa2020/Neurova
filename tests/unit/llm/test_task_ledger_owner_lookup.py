# -*- coding: utf-8 -*-
"""B11：产物文件属主反查不得全量构造 TaskRecord + 排序。

缺陷实形：`serve_generation_file` 每次请求调用 `ledger.list()` 构造全部
TaskRecord 并按 submitted_at 排序，再线性比对文件名——为找一个文件名付出
O(N) 对象构造与 O(N log N) 排序。

判据：
1. `ownerForLocalFilename(name)` 直接扫描锁内原始 `_tasks` 返回匹配项 owner；
2. 无匹配返回空串；多个同名记录时按既有 `list()` 顺序（submitted_at 降序，
   同值保持插入顺序）取首个；
3. `update(local_path=...)` 后结果与实际账本一致；
4. 反查不构造 TaskRecord、不调用 `list()`。
"""
from __future__ import annotations

from neurova.llm.generators import task_ledger as tl
from neurova.llm.generators.task_ledger import GenerationTaskLedger, TaskRecord


def _ledger(tmp_path):
    return GenerationTaskLedger(path=str(tmp_path / "tasks.json"))


class TestTaskLedgerOwnerLookup:
    def test_returns_matching_owner_only(self, tmp_path):
        led = _ledger(tmp_path)
        led.add(TaskRecord(task_id="t1", local_path=str(tmp_path / "a.png"),
                           owner_user_id="u-a", submitted_at=10))
        led.add(TaskRecord(task_id="t2", local_path=str(tmp_path / "b.png"),
                           owner_user_id="u-b", submitted_at=20))

        assert led.ownerForLocalFilename("a.png") == "u-a"
        assert led.ownerForLocalFilename("b.png") == "u-b"
        assert led.ownerForLocalFilename("missing.png") == ""
        assert led.ownerForLocalFilename("") == ""

    def test_multiple_same_filename_follows_existing_list_order(self, tmp_path):
        led = _ledger(tmp_path)
        # 故意让插入顺序与 submitted_at 顺序相反：既有 list() 取 submitted_at 最大者
        led.add(TaskRecord(task_id="older", local_path=str(tmp_path / "dup.png"),
                           owner_user_id="older-owner", submitted_at=100))
        led.add(TaskRecord(task_id="newer", local_path=str(tmp_path / "dup.png"),
                           owner_user_id="newer-owner", submitted_at=200))
        led.add(TaskRecord(task_id="middle", local_path=str(tmp_path / "dup.png"),
                           owner_user_id="middle-owner", submitted_at=150))

        expected = led.list()[0].owner_user_id
        assert expected == "newer-owner"
        assert led.ownerForLocalFilename("dup.png") == expected, (
            "多同名记录须与既有 list() 排序后的首个匹配语义一致"
        )

    def test_update_local_path_keeps_lookup_consistent(self, tmp_path):
        led = _ledger(tmp_path)
        led.add(TaskRecord(task_id="t1", local_path=str(tmp_path / "old.png"),
                           owner_user_id="u1", submitted_at=10))

        assert led.ownerForLocalFilename("old.png") == "u1"
        led.update("t1", local_path=str(tmp_path / "new.png"))
        assert led.ownerForLocalFilename("old.png") == ""
        assert led.ownerForLocalFilename("new.png") == "u1"

    def test_lookup_does_not_construct_task_records(self, tmp_path, monkeypatch):
        led = _ledger(tmp_path)
        led.add(TaskRecord(task_id="t1", local_path=str(tmp_path / "a.png"),
                           owner_user_id="u1", submitted_at=10))

        def _forbidden(*args, **kwargs):
            raise AssertionError("ownerForLocalFilename 不应构造 TaskRecord")

        monkeypatch.setattr(tl, "TaskRecord", _forbidden)
        assert led.ownerForLocalFilename("a.png") == "u1"
