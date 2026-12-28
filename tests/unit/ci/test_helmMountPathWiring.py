# -*- coding: utf-8 -*-
"""C02：Helm 持久化挂载路径必须是模板真实消费的单一配置源。

判据：`database.persistence.mountPath` 一旦配置，Deployment 的 data 卷挂载、
ConfigMap 的应用数据根与数据库路径必须一起跟随；不能再出现绕开该键的
硬编码 `/app/data`、`/app/sessions` 或独立写死的 `/app/data/neurova.db`。
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

CHART = Path(__file__).resolve().parents[3] / "helm" / "neurova"


def _read(relative: str) -> str:
    return (CHART / relative).read_text(encoding="utf-8")


def testDeploymentDataVolumeMountUsesConfiguredMountPath():
    template = _read("templates/deployment-backend.yaml")
    assert re.search(
        r"-\s*name:\s*data\s*\n\s*mountPath:\s*\{\{\s*\.Values\.database\.persistence\.mountPath\s*\}\}",
        template,
    ), "data 卷挂载路径必须消费 database.persistence.mountPath"
    assert not re.search(
        r"-\s*name:\s*data\s*\n\s*mountPath:\s*['\"]?/app/data['\"]?\s*$", template, re.M
    ), "data 卷挂载路径仍硬编码 /app/data，mountPath 修改不会生效"


def testConfigMapDataRootAndDbPathFollowMountPath():
    configmap = _read("templates/configmap.yaml")
    assert re.search(
        r"^\s*NEUROVA_DATA_DIR:\s*\{\{\s*\.Values\.database\.persistence\.mountPath\s*\|\s*quote\s*\}\}",
        configmap,
        re.M,
    ), "NEUROVA_DATA_DIR 必须由 database.persistence.mountPath 驱动"
    dbLines = [
        line for line in configmap.splitlines() if line.strip().startswith("NEUROVA_DB_PATH:")
    ]
    assert len(dbLines) == 1, "NEUROVA_DB_PATH 声明应恰好一处"
    assert ".Values.database.persistence.mountPath" in dbLines[0], (
        "NEUROVA_DB_PATH 缺省必须跟随 persistence.mountPath，改挂载路径后不得仍指旧目录"
    )
    sessionLines = [
        line
        for line in configmap.splitlines()
        if line.strip().startswith("NEUROVA_SESSIONS_DIR:")
    ]
    assert not sessionLines or ".Values.database.persistence.mountPath" in sessionLines[0], (
        "NEUROVA_SESSIONS_DIR 若显式声明必须跟随 mountPath（或留空走数据根默认）"
    )


def testValuesKeepMountPathSingleSourceForDbPath():
    values = yaml.safe_load(_read("values.yaml"))
    database = values["database"]
    assert database["persistence"]["mountPath"] == "/app/data"
    dbPath = database.get("dbPath")
    assert dbPath in ("", None), (
        "database.dbPath 不得写死绝对路径与 mountPath 形成第二份事实源；"
        "留空由模板按 mountPath 推导"
    )
