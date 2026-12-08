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
