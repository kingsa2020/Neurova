# -*- coding: utf-8 -*-
"""Core F-39：health_checker 结果/检查定义读写共用锁，聚合状态与注册不得无锁访问。"""
from __future__ import annotations

import threading

from neurova.core.health_checker import (
    HealthChecker, HealthCheckResult, HealthStatus,
)


def _checkerWithResult():
    checker = HealthChecker()
    checker._results["db"] = HealthCheckResult(name="db", status=HealthStatus.HEALTHY)
    return checker


def testGetOverallStatusRespectsResultsLock():
    checker = _checkerWithResult()
    done = threading.Event()
    checker._resultsLock.acquire()
    try:
        t = threading.Thread(target=lambda: (checker.get_overall_status(), done.set()))
        t.start()
        assert not done.wait(0.1), "get_overall_status 未持有结果锁即遍历共享字典"
    finally:
        checker._resultsLock.release()
    assert done.wait(2.0)


def testRegisterCheckRespectsLock():
    checker = HealthChecker()
    done = threading.Event()
    checker._resultsLock.acquire()
    try:
        t = threading.Thread(target=lambda: (checker.register("x", lambda: (True, "ok")), done.set()))
        t.start()
        assert not done.wait(0.1), "register_check 写 _checks 未与调度读共用锁"
    finally:
        checker._resultsLock.release()
    assert done.wait(2.0)
