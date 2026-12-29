# -*- coding: utf-8 -*-
"""§4.7 前端与 API 契约/死模块守卫（死客户端退役、路由权限、生命周期与 Tauri 单启动）。

判据只读仓库已跟踪源码/配置，不依赖本机未跟踪资料；逐文件单跑全绿并收入 protected 子集。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[3]
NEURUI = PROJECT_ROOT / "NeurUI"


def _read(relative: str) -> str:
    return (PROJECT_ROOT / relative).read_text(encoding="utf-8")


def _extractBlock(source: str, anchor: str) -> str:
    index = source.find(anchor)
    if index == -1:
        return ""
    braceStart = source.find("{", index)
    if braceStart == -1:
        return ""
    depth = 0
    for index in range(braceStart, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[braceStart + 1:index]
    return ""


def testStatsSystemRouteIsSingleAuthenticatedImplementation():
    from neurova.api.auth import get_current_user
    from neurova.api.endpoints import home, stats

    assert not any(route.path == "/stats/system" for route in home.router.routes), (
        "home.router 仍保留无鉴权的 /stats/system 旁路"
    )
    routes = [route for route in stats.router.routes if route.path == "/system"]
    assert len(routes) == 1, "stats.router 必须只保留一个 /system 路由"
    dependencyNames = [getattr(dep.call, "__name__", "") for dep in routes[0].dependant.dependencies]
    assert "get_current_user" in dependencyNames, "stats/system 必须挂 get_current_user 门"

    app = FastAPI()
    app.include_router(stats.router, prefix="/api/v1/stats")
    client = TestClient(app)
    assert client.get("/api/v1/stats/system").status_code == 401, "未认证访问 stats/system 应 401"
    app.dependency_overrides[get_current_user] = lambda: {"user_id": "u1", "role": "admin"}
    response = client.get("/api/v1/stats/system")
    assert response.status_code == 200
    body = response.json()
    assert {"cpu", "memory", "disk", "status", "version"} <= set(body)


def testDeadFrontendClientsAndTestOnlyModulesRetired():
    for name in (
        "agent-communication", "agent-enhancement", "builder", "image", "logs-api",
        "plugins", "runtime", "shared-config", "synonyms",
    ):
        assert not (NEURUI / "src" / "api" / "modules" / f"{name}.ts").exists(), (
            f"零生产引用 API 模块仍在：{name}.ts"
        )
    for relative in (
        "src/api/computer.ts",
        "src/types/computer.ts",
        "src/api/__tests__/computerClient.test.ts",
        "src/animations/index.ts",
        "src/animations/__tests__/index.test.ts",
        "src/types/api.ts",
        "src/styles/tokens.ts",
    ):
        assert not (NEURUI / relative).exists(), f"已退役死模块仍在：{relative}"
    assert (NEURUI / "src" / "styles" / "__tests__" / "tokensFixture.ts").is_file()


def testApiModulesBarrelOnlyKeepsConsumedNamespaces():
    barrel = _read("NeurUI/src/api/modules/index.ts")
    exports = re.findall(r"^export \* as (\w+) from '\./", barrel, re.M)
    assert sorted(exports) == ["enhancedUsersApi", "sandboxApi", "statsApi", "tasksApi"], (
        f"barrel 仍导出零消费者命名空间：{exports}"
    )
    assert "computerApi" not in barrel


def testConsoleDeadExportsRetired():
    text = _read("NeurUI/src/api/modules/console.ts")
    for dead in ("sendConsoleMessage", "uploadConsoleFile", "getConsoleWSUrl"):
        assert dead not in text, f"console 死导出仍在：{dead}"


def testChatPageLifecycleAndUploadGuards():
    source = _read("NeurUI/src/pages/ChatPage.vue")
    assert "const { pendingFiles, addFiles, discardPendingFiles } = usePendingFiles()" in source
    assert "discardPendingFiles()" in source
    unmountStart = source.rindex("historyAnchorObserver?.disconnect()")
    unmountEnd = source.index("\n})\n", unmountStart)
    unmount = source[unmountStart:unmountEnd]
    assert "revokeMessageBlobUrls" not in unmount, "卸载时不得 revoke 仍由 Pinia 持有的消息 blob"
    assert "stopRetryTicker()" in unmount, "卸载未清理 429 重试倒计时器"
    assert "detachChatStreamView" in unmount
    send = _extractBlock(source, "async function sendMessage() {")
    assert "const sendSessionId = currentSessionId.value" in send
    assert "const sendAgentId = agentId.value" in send
    assert "chat.uploadFailed" in send and "pendingFiles.value = [...filesToUpload" in send
    assert "chat.stopFailed" in source and "await stopConsoleChat(sid)" in source
    assert "await stopStreaming()" in source


def testUseChatGuardBeforeStoreWrites():
    source = _read("NeurUI/src/composables/useChat.ts")
    assert "const stillCurrent = () => (isCurrent ? isCurrent() : true)" in source
    guardIndex = source.index("if (!stillCurrent()) return")
    writeIndex = source.index("store.setSessions(mapped)")
    assert guardIndex < writeIndex, "loadSessions 归属守卫必须位于写 store 之前"
    assert "if (stillCurrent()) await switchSession(target)" in source
    assert "if (stillCurrent()) store.setSessions([])" in source


def testCanvasSseCloseAndPollingEnvelope():
    collaboration = _read("NeurUI/src/api/modules/collaboration.ts")
    assert "onClose?: (reason: 'closed' | 'error' | 'aborted') => void" in collaboration
    assert "notifyClose('closed')" in collaboration
    canvas = _read("NeurUI/src/modules/collaboration/CanvasDesignerPage.vue")
    assert "{ onClose: () => { streamEnded = true } }" in canvas
    assert "?? statusRes" in canvas


def testRouterAdminGateAndBreadcrumbAgentGuard():
    router = _read("NeurUI/src/router/index.ts")
    assert "meta: { requiresAdmin: true }" in router
    assert "to.meta.requiresAdmin && authStore.user?.role !== 'admin'" in router
    rsi = _read("NeurUI/src/pages/RsiGovernancePage.vue")
    assert "isAdmin" in rsi and "|| 'admin'" not in rsi
    layout = _read("NeurUI/src/layouts/MainLayout.vue")
    assert "resolveBreadcrumbPath(r.path" in layout
    assert "canCurrentAgent('ontology-studio')" in layout
    assert "canCurrentAgent('graph-workbench')" in layout
    assert "canCurrentAgent('facts')" in layout


def testPermissionCatalogCoversRealRoutesAndLegacyAlias():
    modules = _read("NeurUI/src/config/modules.ts")
    for key in (
        "/projects/:id", "/rsi-governance",
        "/agent/:id/firewall", "/agent/:id/trajectory", "/agent/:id/channel-sharing",
    ):
        assert f"key: '{key}'" in modules, f"权限目录缺真实入口：{key}"
    permissions = _read("NeurUI/src/utils/permissions.ts")
    assert "normalizeModulePath" in permissions
    assert "knowledge-graph" in permissions


def testTauriSingleStartAndDeadAssetsRetired():
    lib = _read("NeurUI/src-tauri/src/lib.rs")
    assert "claimBackendStart" in lib and "BACKEND_START_CLAIMED" in lib
    assert "duplicate trigger" in lib and "skip setup spawn" in lib
    assert 'emit("runtime-status"' not in lib and 'emit("backend-status"' not in lib
    assert 'let _ = app.emit(' not in lib and 'let _ = handle.emit(' not in lib
    assert not (NEURUI / "src-tauri" / ".cargo" / "config.toml").exists()
    assert not (NEURUI / "src-tauri" / "nsis" / "assets" / "header.bmp").exists()
    assert not (NEURUI / "src-tauri" / "nsis" / "assets" / "sidebar.bmp").exists()
    artifacts = (
        "NeurUI/src-tauri/installer-wpf/bin/Neurova-kernel-setup.exe",
        "NeurUI/src-tauri/installer-wpf/bin/version.txt",
        "NeurUI/src-tauri/installer-wpf/single-file",
    )
    for relative in artifacts:
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", relative],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert tracked.returncode != 0, f"跟踪构建产物仍在：{relative}"
    gitignore = _read(".gitignore")
    for relative in artifacts:
        assert relative in gitignore, f"构建产物缺少忽略项：{relative}"


def testQaScriptsAndChatPlaceholderReplaced():
    for name in ("cjk-audit.mjs", "cjk-literal-audit.mjs", "en-text-audit.mjs", "i18n-audit.mjs"):
        assert not (NEURUI / "scripts-qa" / name).exists(), f"零引用 QA 脚本仍在：{name}"
    assert (NEURUI / "scripts-qa" / "duplicate-function-audit.mjs").is_file()
    chat_test = _read("NeurUI/src/stores/__tests__/chat.test.ts")
    assert "useChatStore" in chat_test and "it.todo(" not in chat_test and "describe.skip" not in chat_test


def testDuplicateHelpersHaveSingleSource():
    assert (NEURUI / "src" / "composables" / "useOwnedPreviewSrc.ts").is_file()
    for panel in ("AudioPreviewPanel.vue", "ImagePreviewPanel.vue", "PdfPreviewPanel.vue", "VideoPreviewPanel.vue"):
        source = _read(f"NeurUI/src/components/chat/dock/panels/{panel}")
        assert "useOwnedPreviewSrc" in source
        assert "function releaseSrc" not in source
    assert "export function botPrefixOf" in _read("NeurUI/src/utils/channelPrefix.ts")
    assert "export function isActiveRoutePath" in _read("NeurUI/src/utils/routeActive.ts")
    for page in ("AgentChannelPage.vue", "ChannelIntegrationPage.vue"):
        assert "function botPrefixOf" not in _read(f"NeurUI/src/pages/{page}")
    for component in ("GlassNavGroup.vue", "TopNavMenu.vue"):
        source = _read(f"NeurUI/src/components/{component}")
        assert "function isActiveRoute" not in source
    assert "export function getFileEmoji" in _read("NeurUI/src/utils/fileKind.ts")
    for page in ("AgentFilePage.vue", "FilePage.vue"):
        assert "function getFileIcon" not in _read(f"NeurUI/src/pages/{page}")


def testComputerPageBrowserActionsUseBrowserEndpoints():
    page = _read("NeurUI/src/pages/AgentComputerPage.vue")
    assert "browserScreenshot as browserScreenshotApi" in page
    assert "browserClick as browserClickApi" in page
    assert "browserType as browserTypeApi" in page
    assert "await browserScreenshotApi()" in page
    assert "await browserClickApi(" in page
    assert "await browserTypeApi(" in page
    assert "const browserClick = async () => { await doClick() }" not in page
    assert "const browserType = async () => { await doType() }" not in page
