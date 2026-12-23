# -*- coding: utf-8 -*-
"""§4.10 零散 P3 残余修复守卫。

覆盖本轮收口的可修项：
1. logs list/search 读取事件总线失败必须诚实 500，不得吞成空列表；搜索级别统一走 _entryLevel；
2. 后台 create_task 必须持有强引用（共享 trackBackgroundTask 单源）；
3. OxigraphBackend 按已知租户/agent 命名图查询，不再全库扫描 + 后过滤；
4. SchemaSuggester 暴露公开 catalog 访问面，端点不访问 `_catalog` 私有属性；
5. camofox click_role/fill_role 不再保留未使用的 start 局部变量；
6. 已收口项（funasr 事件循环泄漏/cost_ledger total_tokens/agent_core 未用赋值/mail_outbox reset*）保持关闭。
"""
from __future__ import annotations

import ast
import asyncio
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[3]


class TestLogsEndpointHonesty:
    @staticmethod
    def _request():
        return SimpleNamespace(state=SimpleNamespace(request_id="r1"))

    def test_list_and_search_report_bus_failure(self, monkeypatch):
        from fastapi import HTTPException
        from neurova.api.endpoints import logs as logs_mod

        class _BrokenBus:
            def get_event_log(self, limit=100):
                raise RuntimeError("event bus unavailable")

        import neurova.core.event_bus as event_bus_mod

        monkeypatch.setattr(event_bus_mod, "_global_event_bus", _BrokenBus())

        with pytest.raises(HTTPException) as list_exc:
            asyncio.run(logs_mod.list_logs(self._request(), level=None, source=None, limit=10, offset=0))
        assert list_exc.value.status_code == 500
        assert "event bus unavailable" in str(list_exc.value.detail)

        body = logs_mod.SearchLogsRequest(query="", level=None, source=None, limit=10)
        with pytest.raises(HTTPException) as search_exc:
            asyncio.run(logs_mod.search_logs(self._request(), body))
        assert search_exc.value.status_code == 500
        assert "event bus unavailable" in str(search_exc.value.detail)

    def test_search_normalizes_missing_and_string_priority(self, monkeypatch):
        from neurova.api.endpoints import logs as logs_mod

        entries = [
            {"event": "missing_priority", "source": "svc", "timestamp": 1.0},
            {"priority": "error", "event": "string_priority", "source": "svc", "timestamp": 2.0},
        ]

        class _Bus:
            def get_event_log(self, limit=100):
                return entries[:limit]

        import neurova.core.event_bus as event_bus_mod

        monkeypatch.setattr(event_bus_mod, "_global_event_bus", _Bus())
        body = logs_mod.SearchLogsRequest(query="event", level="info", source=None, limit=10)
        rows = asyncio.run(logs_mod.search_logs(self._request(), body))
        assert [(r.message, r.level) for r in rows] == [
            ("Event: missing_priority", "INFO"),
        ]


class TestBackgroundTaskStrongReferences:
    def test_tracker_retains_task_until_done(self):
        from neurova.core.task_tracker import (
            pendingBackgroundTaskCount,
            trackBackgroundTask,
        )

        async def _run():
            gate = asyncio.Event()
            before = pendingBackgroundTaskCount()

            async def _waiter():
                await gate.wait()

            task = asyncio.create_task(_waiter())
            trackBackgroundTask(task)
            assert pendingBackgroundTaskCount() == before + 1
            gate.set()
            await task
            await asyncio.sleep(0)
            assert pendingBackgroundTaskCount() == before

        asyncio.run(_run())

    def test_all_named_sites_use_shared_tracker(self):
        sites = {
            "neurova/collaboration/room_bus.py": "create_task",
            "neurova/computer_use/browser_manager.py": "create_task",
            "neurova/plugins/plugin_lifecycle.py": "create_task",
            "neurova/voice_memory_bridge.py": "create_task",
            "neurova/tool_layers/delegation_tools.py": "create_task",
            "neurova/agent/protocols/acp_runtime.py": "create_task",
            "neurova/agent/swarm_run_control.py": "create_task",
        }
        missing = []
        for rel in sites:
            src = (REPO / rel).read_text(encoding="utf-8")
            if "trackBackgroundTask" not in src:
                missing.append(rel)
        assert not missing, f"以下文件仍有未持强引用的 create_task: {missing}"

    def test_no_bare_create_task_in_named_sites(self):
        """调用形态检查：这些站点的 create_task 返回值必须交给 trackBackgroundTask。"""
        patterns = {
            "neurova/collaboration/room_bus.py": [
                "trackBackgroundTask(loop.create_task(",
            ],
            "neurova/computer_use/browser_manager.py": [
                "trackBackgroundTask(asyncio.create_task(",
            ],
            "neurova/plugins/plugin_lifecycle.py": [
                "trackBackgroundTask(asyncio.create_task(",
            ],
            "neurova/voice_memory_bridge.py": [
                "trackBackgroundTask(loop.create_task(",
            ],
            "neurova/tool_layers/delegation_tools.py": [
                "trackBackgroundTask(loop.create_task(",
            ],
            "neurova/agent/protocols/acp_runtime.py": [
                "trackBackgroundTask(loop.create_task(",
            ],
            "neurova/agent/swarm_run_control.py": [
                "trackBackgroundTask(runningLoop.create_task(",
            ],
        }
        bad = []
        for rel, needles in patterns.items():
            src = (REPO / rel).read_text(encoding="utf-8")
            if not any(needle in src for needle in needles):
                bad.append(rel)
        assert not bad, f"create_task 未统一经 trackBackgroundTask 持强引用: {bad}"


class TestOxigraphGraphScopedQueries:
    def test_reads_query_known_graphs_not_full_store(self, monkeypatch):
        import neurova.knowledge.ontology.graph_backend as gb

        class _Node:
            def __init__(self, value):
                self.value = value

            def __eq__(self, other):
                return isinstance(other, _Node) and self.value == other.value

            def __hash__(self):
                return hash(self.value)

        class _Quad:
            def __init__(self, subject, predicate, obj, graph_name):
                self.subject = subject
                self.predicate = predicate
                self.object = obj
                self.graph_name = graph_name

        class _Store:
            def __init__(self):
                self.quads = []
                self.graphArgs = []

            def add(self, quad):
                self.quads.append(quad)

            def clear(self):
                self.quads.clear()

            def quads_for_pattern(self, subject, predicate, obj, graph_name=None):
                self.graphArgs.append(None if graph_name is None else graph_name.value)
                rows = []
                for q in self.quads:
                    if subject is not None and q.subject != subject:
                        continue
                    if predicate is not None and q.predicate != predicate:
                        continue
                    if obj is not None and q.object != obj:
                        continue
                    if graph_name is not None and q.graph_name != graph_name:
                        continue
                    rows.append(q)
                return iter(rows)

        fake = SimpleNamespace(
            NamedNode=_Node,
            Literal=lambda value: _Node(value),
            Quad=_Quad,
            Store=_Store,
        )
        monkeypatch.setattr(gb, "_loadOxigraph", lambda: fake)

        backend = gb.OxigraphBackend()
        for tenant, agent in (("t1", "a1"), ("t2", "a2")):
            backend.writeConceptTerm(
                tenantId=tenant, termId="c_%s" % tenant, label="概念-%s" % tenant
            )
            backend.writeTriple(
                tenantId=tenant, agentId=agent, subjectLabel="S-%s" % tenant,
                predicateTermId="linked", objectTerm="O-%s" % tenant,
            )

        backend._store.graphArgs.clear()
        terms = backend.conceptTerms("t1")
        assert [r["term_id"] for r in terms] == ["c_t1"]
        assert backend._store.graphArgs, "读面没有发起 quads_for_pattern"
        assert all(arg is not None for arg in backend._store.graphArgs), (
            f"conceptTerms 仍在全库扫描后过滤: {backend._store.graphArgs}"
        )
        assert all("graph/t1/" in arg for arg in backend._store.graphArgs)

        backend._store.graphArgs.clear()
        rows = backend.activeTriples("t1", "a1")
        assert [r["subject_label"] for r in rows] == ["S-t1"]
        assert backend._store.graphArgs
        assert all(arg is not None for arg in backend._store.graphArgs), (
            f"activeTriples 仍在全库扫描后过滤: {backend._store.graphArgs}"
        )
        assert all("graph/t1/a1" in arg for arg in backend._store.graphArgs)


class TestSchemaSuggesterPublicCatalog:
    def test_catalog_is_public_and_endpoint_does_not_touch_private(self):
        from neurova.knowledge.ontology.schema_suggester import SchemaSuggester

        assert isinstance(
            inspect.getattr_static(SchemaSuggester, "catalog", None), property
        ), "SchemaSuggester 应暴露公开 catalog 属性"
        endpoint = (REPO / "neurova/api/endpoints/knowledge_schema_suggester.py").read_text(
            encoding="utf-8"
        )
        assert "suggester._catalog" not in endpoint, "端点仍在访问 suggester._catalog 私有属性"


class TestCamofoxNoDeadTimingVars:
    def test_click_role_and_fill_role_have_no_unused_start(self):
        path = REPO / "neurova/computer_use/camofox_server_backend.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        bad = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in (
                "click_role", "fill_role",
            ):
                assigned = {}
                used = set()
                for child in ast.walk(node):
                    if isinstance(child, ast.Name):
                        if isinstance(child.ctx, ast.Store):
                            assigned[child.id] = child.lineno
                        else:
                            used.add(child.id)
                for name, lineno in assigned.items():
                    if name not in used and name != "_":
                        bad.append(f"{node.name}:{lineno} {name}")
        assert not bad, f"camofox click_role/fill_role 仍有未使用局部变量: {bad}"


class TestPreviouslyClosedResidualsStayClosed:
    def test_funasr_cost_ledger_agent_core_mail_outbox(self):
        funasr_src = inspect.getsource(
            __import__("neurova.asr.funasr_engine", fromlist=["FunASREngine"]).FunASREngine._transcribe_sync
        )
        assert "new_event_loop" not in funasr_src

        from neurova.evolution.eval.cost_ledger import EvalCostLedger

        ledger = EvalCostLedger()
        ledger.add(task_input="a", arm="baseline", tokens=12, cost_usd=0.01, score=1.0, failed=False)
        assert ledger.summarize().get("total_tokens") == 12

        agent_src = (REPO / "neurova/agent_core.py").read_text(encoding="utf-8")
        assert "computer_use = get_computer_use_manager()" not in agent_src

        mail_src = (REPO / "neurova/agent/mail_outbox.py").read_text(encoding="utf-8")
        assert "resetMailOutbox" not in mail_src
