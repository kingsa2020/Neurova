# -*- coding: utf-8 -*-
"""F-28：孤儿 webhooks/rules_api 面按 R7/§2 退役守卫。

根因：`neurova/api/endpoints/webhooks.py` 与 `rules_api.py` 只有 CRUD/手工测试，
全仓无事件分发或规则执行消费者（写入永不读）；前端 PC 与鸿蒙页面/API 均围绕
两份无执行语义的原型接口构建，`rules_api` 的 condition/action 没有参数与执行器，
无法诚实接线。按修复教义第 7/8 条与协作红线 §2「注册无消费者的模块必须接线或
删除」，整条面退役：后端端点、注册项、PC 页面/API/路由/导航、鸿蒙页面/API/类型/
路由/测试同批删除，保留防火墙规则与渠道 webhook 等真实现。

本守卫锁四件事：
1. 后端退役模块不可导入、文件不存在，注册表不再挂载；
2. PC 前端退役页面与 API 客户端不存在，路由/导航/目录/barrel 零引用；
3. 鸿蒙退役页面/API 契约不存在，门面/路由/测试注册零引用，且类型面不再保留；
4. 反向断言：防火墙规则页与渠道集成等真面仍在（防一刀切误伤）。
"""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]

RETIRED_BACKEND = {
    "neurova.api.endpoints.rules_api": "neurova/api/endpoints/rules_api.py",
    "neurova.api.endpoints.webhooks": "neurova/api/endpoints/webhooks.py",
}

LIVE_BACKEND_MODULES = (
    "neurova.api.endpoints.firewall",
    "neurova.api.endpoints.agent",
    "neurova.api.endpoints.channels",
)

RETIRED_PC_FILES = (
    "NeurUI/src/pages/AgentRulePage.vue",
    "NeurUI/src/pages/WebhookPage.vue",
    "NeurUI/src/api/modules/rules.ts",
    "NeurUI/src/api/modules/webhooks.ts",
)

#: PC 侧不得再出现的精确符号/路由字面量（避免把渠道 webhook 等真面误判）。
PC_FORBIDDEN_TEXT = (
    "AgentRulePage",
    "WebhookPage",
    "from '@/api/modules/rules'",
    "from '@/api/modules/webhooks'",
    "from './rules'",
    "from './webhooks'",
    "'/agent/:id/rules'",
    "agent/:agentId/rules",
    "'/collaboration/webhooks'",
    "/collaboration/webhooks",
)

RETIRED_HARMONY_FILES = (
    "Mobile/harmony/entry/src/main/ets/pages/AgentRulePage.ets",
    "Mobile/harmony/entry/src/main/ets/pages/WebhookPage.ets",
    "Mobile/harmony/entry/src/main/ets/libs/api/modules/WebhookApi.ets",
    "Mobile/harmony/entry/src/ohosTest/ets/test/AgentRulePage.test.ets",
    "Mobile/harmony/entry/src/ohosTest/ets/test/WebhookPage.test.ets",
    "Mobile/harmony/entry/src/ohosTest/ets/test/WebhookApi.test.ets",
)

HARMONY_FORBIDDEN_TEXT = (
    "AgentRulePage",
    "WebhookPage",
    "WebhookApi",
    "AGENT_RULE",
    "RouteNames.WEBHOOK",
    "listRules",
    "createRule",
    "updateRule",
    "removeRule",
    "WebhookEvent",
    "WebhookStatus",
    "interface Rule ",
    "interface Rule{",
    "interface Webhook ",
    "interface Webhook{",
)


def _importable(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        return False


def _read(rel: str) -> str:
    return (PROJECT_ROOT / rel).read_text(encoding="utf-8")


def _hits(rel_files: tuple[str, ...], needles: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for rel in rel_files:
        path = PROJECT_ROOT / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            if needle in text:
                found.append(f"{rel} 仍含 {needle!r}")
    return found


class TestBackendSurfacesRetired:
    def test_modules_are_unimportable(self):
        alive = [name for name in RETIRED_BACKEND if _importable(name)]
        assert not alive, f"F-28 退役后端模块仍可导入（写入永不读的原型面复活）: {alive}"

    def test_files_are_absent(self):
        present = [rel for rel in RETIRED_BACKEND.values() if (PROJECT_ROOT / rel).is_file()]
        assert not present, f"F-28 退役后端文件仍在盘上: {present}"

    def test_registry_no_longer_mounts_them(self):
        endpoints = importlib.import_module("neurova.api.endpoints")
        registered = {module for module, _prefix, _label in endpoints.ENDPOINT_MODULES}
        leftovers = sorted(set(RETIRED_BACKEND) & registered)
        assert not leftovers, f"ENDPOINT_MODULES 仍注册已退役模块: {leftovers}"

    def test_live_backend_faces_survive(self):
        endpoints = importlib.import_module("neurova.api.endpoints")
        registered = {module for module, _prefix, _label in endpoints.ENDPOINT_MODULES}
        for module in LIVE_BACKEND_MODULES:
            assert _importable(module), f"真面模块被连带删除: {module}"
            assert module in registered, f"真面模块未注册: {module}"

    def test_production_and_scripts_have_no_import_of_retired_modules(self):
        offenders: list[str] = []
        for root in ("neurova", "scripts"):
            for path in (PROJECT_ROOT / root).rglob("*.py"):
                text = path.read_text(encoding="utf-8", errors="ignore")
                for needle in ("api.endpoints.rules_api", "api.endpoints.webhooks"):
                    if needle in text:
                        offenders.append(f"{path.relative_to(PROJECT_ROOT)} -> {needle}")
        assert not offenders, "退役模块仍有代码引用:\n" + "\n".join(offenders)


class TestPcSurfacesRetired:
    def test_files_are_absent(self):
        present = [rel for rel in RETIRED_PC_FILES if (PROJECT_ROOT / rel).is_file()]
        assert not present, f"F-28 退役 PC 文件仍在盘上: {present}"

    def test_router_nav_hub_and_barrel_have_no_reference(self):
        files = (
            "NeurUI/src/router/index.ts",
            "NeurUI/src/layouts/MainLayout.vue",
            "NeurUI/src/modules/collaboration/CollaborationHubPage.vue",
            "NeurUI/src/config/modules.ts",
            "NeurUI/src/api/modules/index.ts",
        )
        hits = _hits(files, PC_FORBIDDEN_TEXT)
        assert not hits, "PC 路由/导航/模块目录/barrel 仍指向已退役面:\n" + "\n".join(hits)


class TestHarmonySurfacesRetired:
    def test_files_are_absent(self):
        present = [rel for rel in RETIRED_HARMONY_FILES if (PROJECT_ROOT / rel).is_file()]
        assert not present, f"F-28 退役鸿蒙文件仍在盘上: {present}"

    def test_facade_router_pages_tests_have_no_reference(self):
        files = (
            "Mobile/harmony/entry/src/main/ets/libs/api/ApiFacade.ets",
            "Mobile/harmony/entry/src/main/ets/libs/api/modules/CapabilityApi.ets",
            "Mobile/harmony/entry/src/main/ets/libs/types/index.ets",
            "Mobile/harmony/entry/src/main/ets/routing/Router.ets",
            "Mobile/harmony/entry/src/main/ets/routing/PageMap.ets",
            "Mobile/harmony/entry/src/main/ets/pages/DashboardPage.ets",
            "Mobile/harmony/entry/src/main/ets/pages/AgentDetailPage.ets",
            "Mobile/harmony/entry/src/ohosTest/ets/test/List.test.ets",
            "Mobile/harmony/entry/src/ohosTest/ets/test/ApiRouteGuard.test.ets",
            "Mobile/harmony/entry/src/ohosTest/ets/test/CapabilityApi.test.ets",
        )
        hits = _hits(files, HARMONY_FORBIDDEN_TEXT)
        assert not hits, "鸿蒙门面/路由/页面/测试仍指向已退役面:\n" + "\n".join(hits)

    def test_live_harmony_faces_survive(self):
        assert (PROJECT_ROOT / "Mobile/harmony/entry/src/main/ets/pages/AgentFirewallPage.ets").is_file()
        assert (PROJECT_ROOT / "Mobile/harmony/entry/src/main/ets/pages/ChannelIntegrationPage.ets").is_file()
        runtime_api = _read("Mobile/harmony/entry/src/main/ets/libs/api/modules/RuntimeApi.ets")
        assert "listFirewallRules" in runtime_api, "防火墙规则真面被连带删除"
