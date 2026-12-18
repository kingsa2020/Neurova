# -*- coding: utf-8 -*-
"""F-42：用户组文件原子写/保存失败透传/写锁 + UserModel 池化连接异常路径归还。

根因：
- `UserGroupManager._save_groups` 直接 `open("w")` 写入（中途失败留半截 JSON/清空原文件），
  捕获所有异常只 log 不返回失败；create/update/delete/set_* 写后无视保存结果仍返回成功，
  且 `self.groups` 与文件读改写无并发锁；
- `UserModel` 多处 `conn = self._get_conn()` 仅在成功路径 `conn.close()`，execute 抛异常时
  池化连接不归还（PooledConnection 依赖 close() 归还），异常风暴可耗尽连接池。
"""
from __future__ import annotations

import json
import threading
import time

import pytest


# ---------------------------------------------------------------------------
# 1. UserGroupManager：原子写 / 失败透传 / 回滚 / 写锁
# ---------------------------------------------------------------------------


def testSaveGroupsAtomicOnFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    mgr.create_group("原组", "d")
    path = tmp_path / "user_groups.json"
    before = path.read_text(encoding="utf-8")

    def boom(obj, fp, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(ugm.json, "dump", boom)
    ok = mgr._save_groups()
    assert ok is False, "_save_groups 失败应返回 False（不再静默吞掉）"
    assert path.read_text(encoding="utf-8") == before, "写失败把原文件截断/破坏了"
    assert not list(tmp_path.glob("*.tmp")), "失败后残留 tmp 文件"


def testCreateGroupRollsBackOnSaveFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    monkeypatch.setattr(mgr, "_save_groups", lambda: False)
    with pytest.raises(RuntimeError):
        mgr.create_group("新组", "d")
    assert all(g.name != "新组" for g in mgr.groups.values()), "保存失败仍把组留在内存"


def testUpdateGroupRollbackAndPropagateOnSaveFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    group = mgr.create_group("原名", "d")
    monkeypatch.setattr(mgr, "_save_groups", lambda: False)
    with pytest.raises(RuntimeError):
        mgr.update_group(group.group_id, name="新名")
    assert mgr.get_group(group.group_id).name == "原名", "保存失败未回滚内存字段"


def testDeleteGroupRollbackAndPropagateOnSaveFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    group = mgr.create_group("待删", "d")
    monkeypatch.setattr(mgr, "_save_groups", lambda: False)
    with pytest.raises(RuntimeError):
        mgr.delete_group(group.group_id)
    assert mgr.get_group(group.group_id) is not None, "保存失败却把组从内存删掉了"


def testFieldSettersRollbackAndPropagateOnSaveFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    root = mgr.create_group("根部门", "", group_type="custom")
    child = mgr.create_group("子部门", "", group_type="custom")
    attached = mgr.create_group(
        "已挂父部门", "", group_type="custom", parent_group_id=root.group_id
    )
    monkeypatch.setattr(mgr, "_save_groups", lambda: False)

    with pytest.raises(RuntimeError):
        mgr.set_parent_group(child.group_id, root.group_id)
    assert child.parent_group_id is None

    with pytest.raises(RuntimeError):
        mgr.set_parent_group(attached.group_id, None)
    assert attached.parent_group_id == root.group_id, "保存失败未回滚父组"

    with pytest.raises(RuntimeError):
        mgr.set_allowed_categories(child.group_id, ["rnd"])
    assert child.allowed_categories == []

    with pytest.raises(RuntimeError):
        mgr.set_allowed_modules(child.group_id, ["m1"])
    assert child.allowed_modules == []

    with pytest.raises(RuntimeError):
        mgr.set_default_category(child.group_id, "rnd")
    assert child.default_category is None


def testMembershipWritesRollbackAndPropagateOnSaveFailure(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    group = mgr.create_group("成员组", "d")
    assert mgr.add_user_to_group("alice", group.group_id) is True
    monkeypatch.setattr(mgr, "_save_groups", lambda: False)

    with pytest.raises(RuntimeError):
        mgr.add_user_to_group("bob", group.group_id)
    assert group.members == ["alice"]

    with pytest.raises(RuntimeError):
        mgr.remove_user_from_group("alice", group.group_id)
    assert group.members == ["alice"]


def testWriteOperationsSerializeWithLock(tmp_path, monkeypatch):
    from neurova.auth import user_group_model as ugm

    mgr = ugm.UserGroupManager(data_dir=str(tmp_path))
    active = 0
    peak = 0
    guard = threading.Lock()
    orig_save = mgr._save_groups

    def slow_save():
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        try:
            return orig_save()
        finally:
            with guard:
                active -= 1

    monkeypatch.setattr(mgr, "_save_groups", slow_save)
    barrier = threading.Barrier(4)
    errors = []

    def worker(i):
        try:
            barrier.wait(timeout=5)
            mgr.create_group(f"并发组{i}", "")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors, errors
    assert peak == 1, f"写方法并发进入保存（peak={peak}）——RLock 未串行化"
    assert len([g for g in mgr.groups.values() if not g.is_system]) == 4


# ---------------------------------------------------------------------------
# 2. UserModel：异常路径也必须归还池化连接
# ---------------------------------------------------------------------------


class _Tracker:
    def __init__(self):
        self.created = []

    def new(self):
        conn = _FailingConn(self)
        self.created.append(conn)
        return conn


class _FailingConn:
    """execute/cursor 立即抛错的池化句柄替身；close() 幂等记录归还。"""

    def __init__(self, tracker):
        self.tracker = tracker
        self.closed = False

    def cursor(self):
        raise RuntimeError("boom: simulated query failure")

    def rollback(self):
        return None

    def close(self):
        self.closed = True


def testUserModelClosesConnectionOnQueryException(tmp_path, monkeypatch):
    from neurova.auth.user_model import UserModel

    model = UserModel(db_path=str(tmp_path / "users.db"))
    tracker = _Tracker()
    monkeypatch.setattr(model, "_get_conn", tracker.new)

    calls = [
        ("create_user", lambda: model.create_user("u1", "h")),
        ("get_user_by_id", lambda: model.get_user_by_id(1)),
        ("get_user_by_username", lambda: model.get_user_by_username("u1")),
        ("get_user_by_email", lambda: model.get_user_by_email("e@x")),
        ("get_user_by_oidc_sub", lambda: model.get_user_by_oidc_sub("sub")),
        ("list_users", lambda: model.list_users()),
        ("count_users", lambda: model.count_users()),
        ("update_user", lambda: model.update_user(1, name="x")),
        ("delete_user", lambda: model.delete_user(1)),
        ("increment_login_count", lambda: model.increment_login_count(1)),
        ("increment_failed_attempts", lambda: model.increment_failed_attempts(1)),
        ("log_login", lambda: model.log_login(1)),
        ("get_login_logs", lambda: model.get_login_logs()),
        ("_init_db", lambda: model._init_db()),
    ]
    for name, call in calls:
        tracker.created.clear()
        try:
            call()
        except Exception:
            pass
        assert tracker.created, f"{name} 未借出连接"
        assert all(c.closed for c in tracker.created), f"{name} 异常路径泄漏了池化连接未 close"
