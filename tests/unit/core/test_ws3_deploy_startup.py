# -*- coding: utf-8 -*-
"""WS3 部署/启动加固回归测试（C11/C1/NEW-OPS-3/OPS-02/OPS-04）。

覆盖：
1. Dockerfile 生产阶段默认监听 0.0.0.0（裸镜像端口映射/健康检查可达）
2. NEUROVA_WS_SECRET 注册表 / .env.example / compose / Helm 注入面齐全
3. .dockerignore 排除 .env 系列但放行 .env.example，并排除大目录
4. core.config.clearProxyEnv 清理大小写代理变量，并由启动入口调用
5. start_server LOG_LEVEL 规范化（非法/空回退 INFO 并告警，不启动 uvicorn）
6. start.py 在 scripts.config 求值前加载 .env（临时副本 + 临时 .env 子进程隔离验证）
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))

PROXY_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)


def _gate():
    from scripts.ci import deploy_config_consistency_check as gate

    return gate


# ---------------------------------------------------------------------------
# Dockerfile NEUROVA_HOST=0.0.0.0
# ---------------------------------------------------------------------------
def testDockerfileSetsContainerReachableHost():
    text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert re.search(r"^\s*ENV\s+NEUROVA_HOST=0\.0\.0\.0\s*$", text, re.M), (
        "Dockerfile 未设置 ENV NEUROVA_HOST=0.0.0.0：容器内 start_server 默认绑"
        "127.0.0.1，裸镜像端口映射与 HEALTHCHECK 均不可达"
    )


# ---------------------------------------------------------------------------
# NEUROVA_WS_SECRET 生产必需键
# ---------------------------------------------------------------------------
def testWsSecretRegisteredAsSensitiveWithGenerationHint():
    from neurova.core.env_registry import SPEC_BY_KEY

    spec = SPEC_BY_KEY.get("NEUROVA_WS_SECRET")
    assert spec is not None, "NEUROVA_WS_SECRET 未登记到环境变量注册表"
    assert spec.sensitive is True, "NEUROVA_WS_SECRET 必须标记为敏感键"
    assert "生产" in spec.description or "必须" in spec.description, (
        f"注册表说明应写明生产必需：{spec.description!r}"
    )
    assert "token_urlsafe" in spec.description or "secrets" in spec.description, (
        f"注册表说明应给出生成方式：{spec.description!r}"
    )


def testEnvExampleIncludesEmptyWsSecretAndMatchesRegistry():
    from neurova.core.env_registry import renderEnvExample

    current = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert re.search(r"^NEUROVA_WS_SECRET=$", current, re.M), (
        ".env.example 缺少空值 NEUROVA_WS_SECRET=（敏感值不得预置真实密钥）"
    )
    assert current == renderEnvExample(), ".env.example 与注册表生成结果漂移"


def testComposeDeclaresRequiredWsSecret():
    doc = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    entries = doc["services"]["backend"]["environment"]
    matches = [str(entry) for entry in entries if str(entry).startswith("NEUROVA_WS_SECRET=")]
    assert matches, "docker-compose.yml backend.environment 缺少 NEUROVA_WS_SECRET"
    assert "${NEUROVA_WS_SECRET:?" in matches[0], (
        f"compose 中 NEUROVA_WS_SECRET 应以必填插值注入：{matches[0]!r}"
    )


def testHelmInjectsWsSecretFromSecretWithoutRealValue():
    values = yaml.safe_load((REPO_ROOT / "helm" / "neurova" / "values.yaml").read_text(encoding="utf-8"))
    assert "wsSecret" in values.get("auth", {}), "values.yaml auth 段缺少 wsSecret"
    assert values["auth"]["wsSecret"] == "", "values.yaml 不得硬编码真实 WS 密钥"

    secret = (REPO_ROOT / "helm" / "neurova" / "templates" / "secret.yaml").read_text(encoding="utf-8")
    deployment = (
        REPO_ROOT / "helm" / "neurova" / "templates" / "deployment-backend.yaml"
    ).read_text(encoding="utf-8")
    assert "ws-secret" in secret and ".Values.auth.wsSecret" in secret, (
        "secret.yaml 未提供 wsSecret 的 Secret 键"
    )
    assert "NEUROVA_WS_SECRET" in deployment, "deployment-backend.yaml 未注入 NEUROVA_WS_SECRET"
    assert "ws-secret" in deployment, "deployment-backend.yaml 未引用 ws Secret 键"
    assert "{{- if .Values.auth.wsSecret }}" in secret, (
        "secret.yaml 的 ws Secret 必须受 wsSecret 条件保护（未配置时不得渲染空/半截资源）"
    )
    assert "{{- if .Values.auth.wsSecret }}" in deployment, (
        "deployment-backend.yaml 的 WS env 必须与 Secret 同条件，避免引用不存在的 Secret"
    )


# ---------------------------------------------------------------------------
# .dockerignore
# ---------------------------------------------------------------------------
def testDockerignoreExcludesEnvFilesButAllowsExample():
    gate = _gate()
    assert gate.isDockerignored(".env") is True, ".env 必须被 .dockerignore 排除"
    assert gate.isDockerignored(".env.production") is True, ".env.* 必须被排除"
    assert gate.isDockerignored(".env.example") is False, ".env.example 必须放行"
    rules = gate.dockerignoreRules()
    assert ".env" in rules and ".env.*" in rules and "!.env.example" in rules


def testDockerignoreExcludesLargeDirectoriesWithoutBreakingAssets():
    gate = _gate()
    for path in (
        "Mobile/harmony/entry/src/main/ets/foo.ets",
        "tools/npx-runtime/node.exe",
        "audit-reports/some.md",
        "Temp/cache.bin",
        "artifacts/out.zip",
    ):
        assert gate.isDockerignored(path) is True, f"大目录路径未被排除：{path}"
    # 既有必要放行面不得被追加规则误伤
    for path in (
        "config/cors.json",
        "config/llm_presets/defaults.json",
        "models/embedding/bge-small-zh-v1.5/model.onnx",
        "models/MANIFEST.json",
        "requirements-full.lock",
        "README.md",
    ):
        assert gate.isDockerignored(path) is False, f"必要构建资产被误排除：{path}"


# ---------------------------------------------------------------------------
# 代理变量清理
# ---------------------------------------------------------------------------
def testClearProxyEnvRemovesUpperAndLowercaseForms(monkeypatch):
    from neurova.core import config

    assert hasattr(config, "clearProxyEnv"), "neurova.core.config 缺少 clearProxyEnv 单一入口"
    for key in PROXY_KEYS:
        monkeypatch.setenv(key, "http://127.0.0.1:9")
    monkeypatch.setenv("NEUROVA_TEST_KEEP_PLAIN", "keep")
    present = {key for key in PROXY_KEYS if key in os.environ}

    removed = config.clearProxyEnv()

    for key in PROXY_KEYS:
        assert key not in os.environ, f"代理变量未清理：{key}"
    assert os.environ.get("NEUROVA_TEST_KEEP_PLAIN") == "keep"
    assert {str(key).upper() for key in (removed or [])} == {
        str(key).upper() for key in present
    }, f"清理返回值与实际清理项不一致：removed={removed!r} present={present!r}"


def testStartupEntrypointsInvokeProxyClearAndEnvLoad():
    start_text = (REPO_ROOT / "start.py").read_text(encoding="utf-8")
    server_text = (REPO_ROOT / "start_server.py").read_text(encoding="utf-8")
    assert "clearProxyEnv(" in start_text, "start.py 启动入口未清理代理变量"
    assert "clearProxyEnv(" in server_text, "start_server.py 启动入口未清理代理变量"
    assert "loadEnvFile(" in start_text, "start.py 启动入口未加载 .env"
    assert start_text.index("loadEnvFile(") < start_text.index("from scripts.config import"), (
        "start.py 必须在导入 scripts.config 之前加载 .env，否则 BACKEND_PORT 提前求值"
    )


# ---------------------------------------------------------------------------
# start_server LOG_LEVEL 规范化（NEW-OPS-3）
# ---------------------------------------------------------------------------
def testStartServerNormalizesInvalidAndEmptyLogLevel(monkeypatch, caplog):
    import start_server

    assert hasattr(start_server, "normalizeLogLevelName"), (
        "start_server 缺少日志级别规范化解析函数"
    )
    monkeypatch.setenv("NEUROVA_LOG_LEVEL", "VERBOSE")
    with caplog.at_level(logging.WARNING):
        assert start_server.normalizeLogLevelName() == "INFO"
    assert any("NEUROVA_LOG_LEVEL" in rec.getMessage() for rec in caplog.records), (
        "非法日志级别回退时必须 warning 留痕"
    )

    monkeypatch.setenv("NEUROVA_LOG_LEVEL", " debug ")
    assert start_server.normalizeLogLevelName() == "DEBUG"

    monkeypatch.setenv("NEUROVA_LOG_LEVEL", "")
    assert start_server.normalizeLogLevelName() == "INFO"


@pytest.mark.timeout(60)
def testStartServerModulePassesNormalizedLevelToUvicorn():
    """真实子进程加载 start_server：VERBOSE 不得原样成为 uvicorn 参数。"""
    env = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in {k.lower() for k in PROXY_KEYS}
    }
    env["NEUROVA_LOG_LEVEL"] = "VERBOSE"
    env["PYTHON_DOTENV_DISABLED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import start_server; print('LEVEL=' + start_server._LOG_LEVEL_NAME)",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "LEVEL=INFO" in proc.stdout, (
        f"非法 NEUROVA_LOG_LEVEL 未规范化为 INFO：{proc.stdout!r}"
    )
    source = (REPO_ROOT / "start_server.py").read_text(encoding="utf-8")
    assert "log_level=_LOG_LEVEL_NAME.lower()" in source, (
        "start_server 传给 uvicorn 的应是规范化后的 _LOG_LEVEL_NAME"
    )


# ---------------------------------------------------------------------------
# start.py .env 加载（OPS-02）
# ---------------------------------------------------------------------------
_PROBE = r"""
import importlib.util
import json
import os
import sys

spec = importlib.util.spec_from_file_location("start_under_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
print("__WS3__" + json.dumps({
    "backend_port": module.BACKEND_PORT,
    "proxies": {key: os.environ.get(key) for key in sys.argv[2].split(",") if key},
}, ensure_ascii=False))
"""


def _probeStartImport(tmp_path: Path, dotenv_text: str, extra_env: dict | None = None) -> dict:
    """把 start.py 复制到临时目录（临时 .env 只在临时目录），隔离真实仓库 .env。"""
    tmp_start = tmp_path / "start.py"
    shutil.copy2(REPO_ROOT / "start.py", tmp_start)
    (tmp_path / ".env").write_text(dotenv_text, encoding="utf-8")
    probe = tmp_path / "probe.py"
    probe.write_text(_PROBE, encoding="utf-8")

    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in {k.upper() for k in PROXY_KEYS}
        and key.upper() != "NEUROVA_PORT"
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, str(probe), str(tmp_start), ",".join(PROXY_KEYS)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, (
        f"临时 start.py 子进程失败：\nSTDOUT:\n{proc.stdout[-800:]}\nSTDERR:\n{proc.stderr[-1200:]}"
    )
    for line in proc.stdout.splitlines():
        if line.startswith("__WS3__"):
            return json.loads(line[len("__WS3__"):])
    raise AssertionError(f"探针未输出结果：{proc.stdout!r}")


@pytest.mark.timeout(60)
def testStartPyLoadsDotEnvBeforeScriptsConfigInIsolatedTempCopy(tmp_path):
    result = _probeStartImport(
        tmp_path,
        "NEUROVA_PORT=19527\nHTTPS_PROXY=http://dotenv-proxy.invalid:8080\n",
        extra_env={
            "HTTP_PROXY": "http://env-proxy.invalid:8080",
            "no_proxy": "localhost,127.0.0.1,127.0.0.0/8,[::1],::1",
            "ALL_PROXY": "socks5://env-proxy.invalid:1080",
        },
    )
    assert result["backend_port"] == 19527, (
        f".env 中 NEUROVA_PORT 未在 scripts.config 求值前生效：{result}"
    )
    assert all(value is None for value in result["proxies"].values()), (
        f"start.py 启动入口未清除代理变量：{result['proxies']}"
    )


@pytest.mark.timeout(60)
def testStartPyExplicitEnvironmentWinsOverDotEnv(tmp_path):
    result = _probeStartImport(
        tmp_path,
        "NEUROVA_PORT=19527\n",
        extra_env={"NEUROVA_PORT": "19528"},
    )
    assert result["backend_port"] == 19528, (
        f"进程环境变量应优先于 .env（override=False）：{result}"
    )
