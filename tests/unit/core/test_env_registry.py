from __future__ import annotations

import importlib
import os
import subprocess
import pytest
import sys
from pathlib import Path

from scripts.ci import deploy_config_consistency_check as deploy


ROOT = Path(__file__).resolve().parents[3]


def _registry():
    return importlib.import_module("neurova.core.env_registry")


def testEnvExampleGeneratorExists():
    script = ROOT / "scripts" / "generate_env_example.py"
    assert script.is_file(), "环境变量示例必须由注册表生成器维护"


def testEnvExampleMatchesRegistryOutput():
    rendered = _registry().renderEnvExample()
    current = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert current == rendered, ".env.example 与注册表生成结果漂移"


def testSensitiveEnvExampleValuesStayEmpty():
    rendered = _registry().renderEnvExample()
    values = {
        line.split("=", 1)[0]: line.split("=", 1)[1]
        for line in rendered.splitlines()
        if line and not line.startswith("#") and "=" in line
    }
    for spec in _registry().ENV_SPECS:
        if spec.sensitive:
            assert values[spec.key] == "", f"敏感配置 {spec.key} 不得带示例值"


def testDeployDeclaredKeysAreRegistered():
    registered = _registry().registeredEnvKeys()
    compose = deploy.parse_compose()
    helm = deploy.parse_helm()
    declared = set(compose["backend"]["env"]) | set(compose.get("frontend", {}).get("env", {}))
    declared |= {entry["name"] for entry in helm["base"]["backend"].get("env") or []}
    declared |= set(deploy._configmap_env_keys(helm["configmap"]))
    missing = sorted(declared - registered - deploy.ENV_ALLOWLIST)
    assert missing == [], f"部署声明缺少注册表元数据: {missing}"


def testExternalApiSecretMapsReuseRegistryObjects():
    registry = _registry()
    external = importlib.import_module("neurova.collaboration.neurflow.external_api")
    for name in (
        "IMAGE_KEY_NAMES",
        "VIDEO_KEY_NAMES",
        "COMMERCE_KEY_NAMES",
        "PUBLISH_KEY_NAMES",
        "AMAZON_SP_KEY_NAMES",
        "AMAZON_ADS_KEY_NAMES",
        "TAOBAO_KEY_NAMES",
        "JD_KEY_NAMES",
        "PDD_KEY_NAMES",
        "DOUYIN_ECOM_KEY_NAMES",
        "TIKTOK_SHOP_KEY_NAMES",
        "ALIBABA1688_KEY_NAMES",
        "XHS_KEY_NAMES",
        "XIANYU_KEY_NAMES",
    ):
        assert getattr(external, name) is getattr(registry, name), f"{name} 存在第二份密钥定义"


@pytest.mark.timeout(20)
def testGeneratorCheckModeReportsDrift(tmp_path):
    registry = _registry()
    target = tmp_path / ".env.example"
    target.write_text("NEUROVA_PORT=1\n", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "generate_env_example.py"),
            "--check",
            "--path",
            str(target),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        timeout=15,
    )
    assert result.returncode == 1
    assert registry.ENV_SPECS


def testCoreSecurityDefaultsMatchCodeReadPoints(monkeypatch):
    """A01-01：注册表默认必须等于生产代码读点缺省，不得把安全默认反转。"""
    registry = _registry()
    defaults = {spec.key: spec.default for spec in registry.ENV_SPECS}

    from neurova.core import server_bootstrap

    assert server_bootstrap.DEFAULT_HOST == "127.0.0.1", (
        f".env.example 默认绑定 {defaults['NEUROVA_HOST']!r} 反转了 start_server 的回环默认"
    )
    assert defaults["NEUROVA_HOST"] == server_bootstrap.DEFAULT_HOST
    start_server = (ROOT / "start_server.py").read_text(encoding="utf-8")
    assert "resolveBindAddress" in start_server

    monkeypatch.delenv("NEUROVA_METRICS_ACCESS", raising=False)
    from neurova.api.metrics_access import get_metrics_access_mode

    assert defaults["NEUROVA_METRICS_ACCESS"] == get_metrics_access_mode() == "local"

    monkeypatch.delenv("NEUROVA_ENV", raising=False)
    monkeypatch.delenv("NEUROVA_DEBUG", raising=False)
    from neurova.api import auth as auth_module

    assert auth_module._is_production() is True
    assert defaults["NEUROVA_ENV"] == "production"
