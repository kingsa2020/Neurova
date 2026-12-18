# -*- coding: utf-8 -*-
"""默认健康检查注册（自 app.py 迁出，批次 5 第二刀）。

三个检查沿用既有判据不变：
- database：轻量独立连接 SELECT 1 探测（不走业务连接池，池空时阻塞 30s 不适合探测）；
  落点走数据根（原裸文件名随 CWD 漂移会误报 degraded）。
- memory/disk：psutil 不可用时诚实返回跳过，不假装健康。
"""

from __future__ import annotations


def _make_database_health_check(db_path: str = ""):
    """构造 database 健康检查闭包（可注入 db_path 供测试）。

    刻意不走业务连接池：池 get_connection 空池时阻塞等待 30s，
    健康探测需要轻量独立、不与业务争连接。

    默认库落点走数据根（原值裸文件名 `"neurova_memory.db"` 随 CWD 漂移，
    健康检查会连到一个并不存在的库并误报 degraded）。
    """
    from neurova.core.database import defaultDbPath

    resolved = db_path or defaultDbPath()

    def check_database():
        try:
            import sqlite3

            conn = sqlite3.connect(resolved, timeout=3)
            try:
                conn.execute("SELECT 1").fetchone()
            finally:
                conn.close()
            return True, "database reachable (SELECT 1 ok)"
        except Exception as exc:
            return False, f"database check failed: {exc}"

    return check_database


def _register_default_health_checks(health_checker) -> None:
    """
    注册默认的系统健康检查
    """
    from neurova.core.health_checker import CheckType

    # 数据库检查（真连库：SELECT 1 探测 + 失败上报，替代原硬编码假检查）
    health_checker.register(
        name="database",
        check_func=_make_database_health_check(),
        check_type=CheckType.READINESS,
        description="Database connectivity check",
        critical=True,
    )

    # 内存检查
    def check_memory():
        try:
            import psutil

            mem = psutil.virtual_memory()
            if mem.percent > 90:
                return False, f"Memory usage critical: {mem.percent}%"
            if mem.percent > 80:
                return True, f"Memory usage high: {mem.percent}%"
            return True, f"Memory OK: {mem.percent}%"
        except ImportError:
            return True, "psutil not available, skip memory check"

    health_checker.register(
        name="memory",
        check_func=check_memory,
        check_type=CheckType.LIVENESS,
        description="System memory check",
    )

    # 磁盘检查
    def check_disk():
        try:
            import psutil

            disk = psutil.disk_usage("/")
            if disk.percent > 95:
                return False, f"Disk usage critical: {disk.percent}%"
            return True, f"Disk OK: {disk.percent}%"
        except ImportError:
            return False, "psutil not available, disk check unavailable"
        except Exception as exc:
            return False, f"Disk check failed: {exc}"

    health_checker.register(
        name="disk",
        check_func=check_disk,
        check_type=CheckType.LIVENESS,
        description="Disk space check",
    )

    # N-06 告警规则：凭据选择/轮换 fail-closed 近窗出现即降级。
    # 读数单源是 metrics 的时间点队列；本检查不重算、不缓存第二份计数。
    health_checker.register(
        name="credential_pool_fail_closed",
        check_func=_make_credentialFailClosedAlert(),
        check_type=CheckType.DEPENDENCY,
        description="Credential selection/rotation fail-closed alert (N-06)",
    )


def _make_credentialFailClosedAlert(windowSeconds: float = 300.0):
    """构造 fail-closed 近窗告警检查（可注入窗口供测试）。"""

    def check():
        from neurova.core.metrics import get_metrics

        try:
            count = get_metrics().credentialSelectionFailuresRecent(windowSeconds)
        except Exception as exc:  # noqa: BLE001 - 读数不可得如实报，不假装健康
            return False, f"credential fail-closed metrics unavailable: {exc}"
        if count:
            return False, (
                f"credential selection/rotation fail-closed x{count} "
                f"in last {int(windowSeconds)}s（封禁库/选择路径异常，见 /metrics）"
            )
        return True, f"no credential fail-closed in last {int(windowSeconds)}s"

    return check
