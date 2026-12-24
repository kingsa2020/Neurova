# -*- coding: utf-8 -*-
"""未修复项清单 OPS-03/06/08/12/13/14/18/19/21/22/23 收口判据。

全部判据读仓库活事实源（源码/配置/文档/AST），不依赖本机未跟踪文件；
红→绿由本次修复批实证。
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TESTS_ROOT = ROOT / "tests"


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def testContributingFrontendGatesMatchReality():
    text = _read("CONTRIBUTING.md")
    for command in ("npm run lint:check", "npm run test", "npx vue-tsc --noEmit"):
        assert command in text, f"CONTRIBUTING 测试纪律缺少前端实跑门: {command}"
    assert "跑不了" not in text, "CONTRIBUTING 仍声称 eslint 盘点不可用"
    assert "不列为验收项" not in text, "CONTRIBUTING 仍把 lint 排除在验收项外"
    assert "无 eslint 配置" not in text, "CONTRIBUTING 仍保留旧 eslint 配置缺失说明"
    assert "python scripts/githooks/install.py" in text, (
        "CONTRIBUTING 未给出提交门钩子安装入口"
    )


def testHelmDocsValuesAndTemplatesHaveNoDeadLogOrLlmKey():
    chartReadme = _read("helm/neurova/README.md")
    assert "NEUROVA_LOG_LEVEL" in chartReadme
    assert re.search(r"^\s*-\s*name:\s*LOG_LEVEL\b", chartReadme, re.M) is None, (
        "Helm Chart README 仍示范应用零读取的 LOG_LEVEL"
    )
    rootReadme = _read("helm/README.md")
    assert "多副本，高可用" not in rootReadme, "根 Helm README 仍把生产模板标成多副本高可用"
    assert "SQLite" in rootReadme and "单副本" in rootReadme, (
        "根 Helm README 未说明 SQLite 生产单副本约束"
    )
    assert "replicaCount: 3" not in rootReadme, "根 Helm README 仍指导 SQLite 下三副本"

    values = _read("helm/neurova/values.yaml")
    for dead in ("apiKeySecret", "apiKeyKey", "apiKey:"):
        assert dead not in values, f"values.yaml 仍保留死配置 llm.{dead}"
    assert "LLM_API_KEY" not in _read("helm/neurova/templates/secret.yaml"), (
        "secret.yaml 仍创建无人读取的 LLM API Key Secret"
    )
    assert "LLM_API_KEY" not in _read("helm/neurova/templates/deployment-backend.yaml"), (
        "deployment-backend.yaml 仍注入无人读取的 LLM_API_KEY"
    )
    assert "llm.apiKeySecret" not in _read("helm/neurova-architecture.html"), (
        "架构 HTML 仍登记死配置 llm.apiKeySecret"
    )
    for path in ("helm/neurova/README.md", "helm/README.md"):
        assert "apiKeySecret" not in _read(path), f"{path} 仍引用 apiKeySecret"


def testDockerfileRuntimeUidMatchesHelmSecurityContext():
    dockerfile = _read("Dockerfile")
    assert re.search(r"groupadd\s+-g\s+1000\s+neurova", dockerfile), (
        "Dockerfile 未把运行组固定为 Helm 使用的 GID 1000"
    )
    assert re.search(r"useradd[^\n]*-u\s+1000[^\n]*neurova", dockerfile), (
        "Dockerfile 未把运行用户固定为 Helm 使用的 UID 1000"
    )
    values = _read("helm/neurova/values.yaml")
    assert re.search(r"runAsUser:\s*1000\b", values)
    assert re.search(r"runAsGroup:\s*1000\b", values)


def testModelReadmeUsesExternalLinksInsteadOfBrokenRelativePaths():
    text = _read("models/embedding/bge-small-zh-v1.5/README.md")
    assert "](./FlagEmbedding" not in text, "模型 README 仍含断链相对路径 ./FlagEmbedding"
    assert "https://github.com/FlagOpen/FlagEmbedding/blob/master/FlagEmbedding/llm_embedder/README.md" in text
    assert "https://github.com/FlagOpen/FlagEmbedding/blob/master/FlagEmbedding/reranker/README.md" in text


def testManifestAsrAndNodeVersionsAlignWithSingleSources():
    manifest = json.loads(_read("models/MANIFEST.json"))
    requirements = _read("requirements.txt")
    matching = re.search(r"^funasr(\s*[><=~!][^\s#]+)", requirements, re.M)
    assert matching, "requirements.txt 未声明 funasr 版本约束"
    asrSpecs = {
        entry["spec"] for entry in manifest["runtime"]["asr"]["enginePackages"]
        if str(entry.get("import")) == "funasr"
    }
    assert asrSpecs == {f"funasr{matching.group(1).strip()}"}, (
        f"MANIFEST funasr 规格与环境声明漂移: {asrSpecs} vs {matching.group(0)}"
    )

    workflow = _read(".github/workflows/ci.yml")
    ciMajor = re.search(r'node-version:\s*"(\d+)"', workflow).group(1)
    nodeSpec = manifest["runtime"]["node"]
    assert nodeSpec["version"].startswith(f"{ciMajor}."), (
        f"MANIFEST runtime.node.version={nodeSpec['version']} 与 CI Node {ciMajor} 不同源"
    )
    rootPkg = json.loads(_read("NeurUI/package.json"))
    from packaging.specifiers import SpecifierSet

    assert nodeSpec["version"] in SpecifierSet(rootPkg["engines"]["node"]), (
        "清单中的 Node 运行时版本不满足前端 engines 约束"
    )
    for url in nodeSpec["urls"]:
        assert nodeSpec["version"] in url


def testCiFrontendPathGateAndProtectedCoverage():
    for relative in (".cnb.yml", ".github/workflows/ci.yml"):
        text = _read(relative)
        assert "python scripts/check_frontend_api_paths.py" in text, (
            f"{relative} 未接入前端 API 路径契约门"
        )
    protected = {
        line.split("#", 1)[0].strip()
        for line in _read("scripts/ci/protected_tests.txt").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    sharded = set()
    for shard in sorted((ROOT / "scripts/ci").glob("protected_tests.*.txt")):
        sharded.update(
            line.split("#", 1)[0].strip()
            for line in shard.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        )
    for entry in (
        "tests/unit/api/test_contractSnapshotGates.py",
        "tests/unit/ci/test_unfixedItemsOpsContract.py",
    ):
        assert entry in protected, f"{entry} 未登记进 protected_tests.txt"
        assert entry in sharded, f"{entry} 未分片进 protected_tests.*.txt"
    assert "tests/unit/tools/test_tool_catalog.py" in protected


def testStartupBootstrapIsSingleSourceWithExplicitPriority(monkeypatch):
    from neurova.core import server_bootstrap

    assert server_bootstrap.DEFAULT_HOST == "127.0.0.1"
    assert server_bootstrap.DEFAULT_PORT == 9527

    monkeypatch.setenv("NEUROVA_HOST", "0.0.0.0")
    monkeypatch.setenv("NEUROVA_PORT", "19527")
    assert server_bootstrap.resolveBindAddress() == ("0.0.0.0", 19527)
    assert server_bootstrap.resolveBindAddress(host="127.0.0.1", port=19528) == (
        "127.0.0.1",
        19528,
    ), "显式参数未优先于环境变量"

    monkeypatch.delenv("NEUROVA_HOST", raising=False)
    monkeypatch.delenv("NEUROVA_PORT", raising=False)
    assert server_bootstrap.resolveBindAddress() == ("127.0.0.1", 9527)

    # .env 装配先于解析：模拟 loadEnvFile 写入环境，resolve 必须读到它
    from neurova.core import config

    monkeypatch.setattr(
        config,
        "loadEnvFile",
        lambda *a, **k: (monkeypatch.setenv("NEUROVA_PORT", "19529") or True),
    )
    monkeypatch.setattr(config, "clearProxyEnv", lambda: [])
    server_bootstrap.prepareServerEnvironment()
    assert server_bootstrap.resolveBindAddress()[1] == 19529

    import inspect

    from neurova.api import app as appModule

    sig = inspect.signature(appModule.run_server)
    assert sig.parameters["host"].default is None
    assert sig.parameters["port"].default is None
    assert "resolveBindAddress" in inspect.getsource(appModule.run_server)
    assert "bootstrapRuntimeServices" in inspect.getsource(appModule.run_server)
    startSrc = _read("start_server.py")
    assert "resolveBindAddress" in startSrc
    assert "bootstrapRuntimeServices" in startSrc
    startPy = _read("start.py")
    assert "NEUROVA_HOST" in startPy and '"--host"' in startPy, (
        "start.py 未暴露 --host 或未把显式地址传给后端子进程"
    )


def testEnvRegistryMatchesCodeAndRemovesDeadKey():
    from neurova.core import env_registry

    assert "NEUROVA_FRONTEND_URL" not in env_registry.SPEC_BY_KEY, (
        "NEUROVA_FRONTEND_URL 是零读取死键，应移除"
    )
    assert "NEUROVA_FRONTEND_URL" not in _read(".env.example")
    logSpec = env_registry.SPEC_BY_KEY["NEUROVA_LOG_LEVEL"]
    assert "start_server.py" in logSpec.consumers
    assert "api.app" in logSpec.consumers
    assert not {"start.py", "core.logger"} & set(logSpec.consumers), (
        f"NEUROVA_LOG_LEVEL consumers 仍不实: {logSpec.consumers}"
    )
    for key in (
        "NEUROVA_SERVICE_TOKEN",
        "NEUROVA_SECRET_KEY",
        "NEUROVA_JWT_SECRET_KEY",
        "NEUROVA_BOOTSTRAP_ADMIN_TOKEN",
        "NEUROVA_MQTT_PASSWORD",
        "NEUROVA_RELAY_ENROLLMENT_TOKEN",
        "NEUROVA_RELAY_TLS_KEY",
        "NEUROVA_PUSH_HARMONY_CLIENT_SECRET",
        "NEUROVA_KB_WEBHOOK_SECRET",
        "NEUROVA_HEALTH_TOKEN",
    ):
        spec = env_registry.SPEC_BY_KEY.get(key)
        assert spec is not None, f"安全环境键 {key} 未登记"
        assert spec.sensitive is True, f"安全环境键 {key} 未标记 sensitive"
    assert _read(".env.example") == env_registry.renderEnvExample()


def testNoTestFunctionBodyIsOnlyPass():
    from tests import ast_scan

    refs = [
        ref for ref in ast_scan.sourceRefsUnder(TESTS_ROOT, ".py", hints=("pass",))
        if ref.path.name.startswith("test_") and "__pycache__" not in ref.path.parts
    ]
    assert len(refs) > 300, f"扫描面现读 {len(refs)} 档（根/预筛写错时零命中不算干净）"
    offenders = []
    for ref in refs:
        try:
            tree = ast_scan.parseSource(ref.code, filename=str(ref.path))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test"):
                continue
            body = [
                item for item in node.body
                if not (
                    isinstance(item, ast.Expr)
                    and isinstance(item.value, ast.Constant)
                    and isinstance(item.value.value, str)
                )
            ]
            if body and all(isinstance(item, ast.Pass) for item in body):
                offenders.append(f"{ref.path.relative_to(ROOT)}:{node.lineno}:{node.name}")
    assert not offenders, "测试套件仍存在空壳 pass 用例:\n" + "\n".join(offenders)


def testLegacyTestLayoutInventoryFreezesOnlyKnownDebt():
    inventory = json.loads(_read("scripts/ci/legacy_test_directories.json"))
    standard = set(inventory["standardRoots"]) | set(inventory["supportRoots"]) | {"__pycache__"}
    allTestPy = [
        path for path in TESTS_ROOT.rglob("*.py") if "__pycache__" not in path.parts
    ]
    assert len(allTestPy) > 1000, f"扫描面现读 {len(allTestPy)} 档（根写错时零命中不算干净）"
    actualDirs = {}
    for path in TESTS_ROOT.iterdir():
        if not path.is_dir() or path.name in standard:
            continue
        pyFiles = [item for item in path.rglob("*.py") if "__pycache__" not in item.parts]
        if pyFiles:
            actualDirs[f"tests/{path.name}"] = len(pyFiles)
    declaredDirs = {
        name: entry["files"] for name, entry in inventory["legacyDirectories"].items()
    }
    assert actualDirs == declaredDirs, (
        "遗留测试目录与迁移清单不一致（新增标准层外目录或未更新清单）:\n"
        f"  实际={actualDirs}\n  清单={declaredDirs}"
    )
    groups = {}
    for path in allTestPy:
        groups.setdefault(path.name, []).append(path.relative_to(ROOT).as_posix())
    actualDuplicates = {
        name: sorted(paths)
        for name, paths in groups.items()
        if len(paths) > 1 and name not in ("__init__.py", "conftest.py")
    }
    assert actualDuplicates == inventory["knownDuplicateBasenames"], (
        "同名测试文件组与登记清单漂移（定向运行 basename 歧义面变化）"
    )
    contributing = _read("CONTRIBUTING.md")
    assert "legacy_test_directories.json" in contributing
    assert "--import-mode=importlib" in contributing


def testLfsModelAssetIntegrityGuardIsWired(tmp_path):
    from neurova.core.asset_integrity import (
        isLfsPointer,
        validateModelAssets,
    )

    assert isLfsPointer(b"version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 1\n")
    assert not isLfsPointer(b"\x08\x07\x12\x07pytorch")
    assert validateModelAssets(ROOT, ["models/embedding/bge-small-zh-v1.5/model.onnx"]) == []

    pointerFile = tmp_path / "model.onnx"
    pointerFile.write_text(
        "version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 123\n",
        encoding="utf-8",
    )
    problems = validateModelAssets(tmp_path, ["model.onnx"])
    assert problems and "指针" in problems[0], "指向量资产未被判红（校验门空转）"
    assert "asset_integrity" in _read("Dockerfile")
    cnb = yaml.safe_load(_read(".cnb.yml"))
    dockerPipeline = next(
        pipeline for pipeline in cnb["main"]["api_trigger_docker_image"]
        if isinstance(pipeline, dict) and pipeline.get("name") == "docker-image"
    )
    scripts = "\n".join(
        str(stage.get("script") or "")
        for stage in dockerPipeline.get("stages") or []
        if isinstance(stage, dict)
    )
    assert "asset_integrity" in scripts, "CNB docker-image 管线未在构建前校验 LFS 资产非指针"