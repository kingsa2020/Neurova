# -*- coding: utf-8 -*-
"""B6 余项：SkillService manifest 保存/用量读取必须持锁（并发安全）。

根因（2026-12-17 审计 B6 / F-08）：
- `_save_manifest` 自身不持 `self._lock`，多个方法在释放锁后调用它；并发
  json.dump(self._skills) 可与另一线程的字典修改交错（dictionary changed size /
  旧快照覆盖新状态）；
- `get_skill_usage` 无锁读 `_skills`。
"""

from __future__ import annotations

import threading
import time

from neurova.skills.skill_service import SkillService


def _service(tmp_path):
    svc = SkillService(agent_id="b6-lock", skills_dir=str(tmp_path / "skills"))
    svc._skills["s1"] = {
        "name": "s1",
        "description": "probe",
        "usage": {"use_count": 1, "success_count": 1, "last_used_at_ms": 1},
    }
    return svc


def _assertBlocksWhileLockHeld(svc, fn, label):
    done = threading.Event()

    def worker():
        fn()
        done.set()

    thread = threading.Thread(target=worker, daemon=True)
    with svc._lock:
        thread.start()
        time.sleep(0.15)
        assert not done.is_set(), f"{label} 未在 self._lock 内执行（并发修改/读竞态）"
    thread.join(timeout=3)
    assert done.is_set(), f"{label} 释放锁后未继续完成"


def testSaveManifestAcquiresLock(tmp_path):
    svc = _service(tmp_path)
    _assertBlocksWhileLockHeld(svc, svc._save_manifest, "_save_manifest")


def testGetSkillUsageAcquiresLock(tmp_path):
    svc = _service(tmp_path)
    _assertBlocksWhileLockHeld(svc, lambda: svc.get_skill_usage("s1"), "get_skill_usage")


def testConcurrentUsageWritesAllPersist(tmp_path):
    svc = _service(tmp_path)
    errors = []

    def bump(idx):
        try:
            for _ in range(25):
                svc.record_skill_usage("s1", success=True)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=bump, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errors, f"并发 record_skill_usage 抛出异常：{errors}"
    usage = svc.get_skill_usage("s1")
    assert usage["use_count"] == 1 + 4 * 25
