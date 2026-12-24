# -*- coding: utf-8 -*-
"""后端启动入口共享 bootstrap：默认地址/端口、优先级、日志级别与运行期装配。

单源约定（OPS-03/06）：
- 默认值 `DEFAULT_HOST = 127.0.0.1`、`DEFAULT_PORT = 9527` 只在这里定义；
  `start_server.py`、`neurova.api.app::run_server`、`scripts.config` 全部引用；
- 解析优先级：显式参数 > 进程环境 > `.env`（loadEnvFile override=False）> 默认；
- `NEUROVA_LOG_LEVEL` 规范化只在这里实现，`start_server.py` 与 `run_server`
  共用同一入口；此前 `start_server` 持有一份实现、`run_server` 完全不读日志键。
"""

from __future__ import annotations

import logging
import os
from typing import Optional, Tuple

from neurova.core import config

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9527

VALID_LOG_LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
DEFAULT_LOG_LEVEL_NAME = "INFO"


def prepareServerEnvironment() -> None:
    """装配 `.env` 并清理宿主代理变量（两个启动入口共用同一顺序）。"""
    config.loadEnvFile()
    config.clearProxyEnv()


def resolveBindAddress(
    host: Optional[str] = None, port: Optional[int] = None
) -> Tuple[str, int]:
    """按「显式参数 > 环境/已加载 .env > 默认」解析监听地址与端口。"""
    resolvedHost = host if host is not None else config.get("NEUROVA_HOST", DEFAULT_HOST)
    resolvedPort = port if port is not None else config.get_int("NEUROVA_PORT", DEFAULT_PORT)
    return str(resolvedHost), int(resolvedPort)


def normalizeLogLevelName(raw: Optional[str] = None) -> str:
    """把 NEUROVA_LOG_LEVEL 规范到 logging/uvicorn 都认识的白名单级别。"""
    if raw is None:
        raw = os.environ.get("NEUROVA_LOG_LEVEL")
    if raw is None:
        return DEFAULT_LOG_LEVEL_NAME
    name = str(raw).strip().upper()
    if name in VALID_LOG_LEVEL_NAMES:
        return name
    logging.getLogger(__name__).warning(
        "NEUROVA_LOG_LEVEL=%r 非法或为空，回退为 %s（可选值：%s）",
        raw,
        DEFAULT_LOG_LEVEL_NAME,
        "/".join(VALID_LOG_LEVEL_NAMES),
    )
    return DEFAULT_LOG_LEVEL_NAME


def resolveLogLevelName(debug: bool = False) -> str:
    """调试开关优先；否则读并规范化 NEUROVA_LOG_LEVEL。"""
    if debug:
        return "DEBUG"
    return normalizeLogLevelName()


def bootstrapRuntimeServices() -> None:
    """端口预检之后的统一运行期预检/装配（torch/进化/RSI 回执/工具防护）。

    每一步失败只告警不阻断启动；`start_server` 与 `run_server` 共用本函数，
    消除入口 #3 缺席这些装配的行为分叉。
    """
    # 安装新版后的数据库自动升级：检测数据版本（库 user_version）并应用未执行迁移。
    # 1.0.0 → 1.0.1-beta1 起引入；数据版本标记命中时零成本跳过。
    try:
        from neurova.core.db_upgrade import ensure_data_upgraded

        _upgrade_report = ensure_data_upgraded()
        if not _upgrade_report.get("skipped"):
            _applied = len(_upgrade_report.get("applied") or [])
            _errors = len(_upgrade_report.get("errors") or [])
            if _applied or _errors:
                print(f"[db_upgrade] 数据库升级：应用 {_applied} 项，错误 {_errors} 项")
    except Exception as upgradeErr:  # noqa: BLE001 - 升级检查失败不阻断启动
        print(f"Warning: 数据库升级检查失败（忽略）: {upgradeErr}")

    try:
        from neurova.core.env_check import preflight_torch_runtime

        preflight_torch_runtime()
    except Exception as envErr:  # noqa: BLE001 - 预检失败不阻断启动
        print(f"Warning: torch 环境预检失败（忽略）: {envErr}")

    try:
        from neurova.evolution.closed_loop import bootstrap_evolution_persistence

        bootstrap_evolution_persistence()
    except Exception as persistErr:  # noqa: BLE001 - 权重恢复失败不阻断启动
        print(f"Warning: 进化权重恢复失败（忽略）: {persistErr}")

    try:
        from neurova.core.data_root import dataLanding

        os.environ.setdefault(
            "NEUROVA_RSI_RECEIPTS", str(dataLanding("evolution", "rsi_receipts.jsonl"))
        )
        os.environ.setdefault(
            "NEUROVA_EVOLUTION_ROLLBACK", str(dataLanding("evolution", "rsi_rollback.json"))
        )
    except Exception as receiptErr:  # noqa: BLE001
        print(f"Warning: 回执路径注入失败（忽略）: {receiptErr}")

    try:
        from neurova.evolution.closed_loop import bootstrap_evolution_protections

        protections = bootstrap_evolution_protections()
        if any(protections.values()):
            print(f"工具层防护已装配: {protections}")
    except Exception as protectErr:  # noqa: BLE001 - 防护装配失败不阻断启动
        print(f"Warning: 工具层防护装配失败（忽略）: {protectErr}")