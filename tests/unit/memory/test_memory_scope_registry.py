"""记忆口径根因测试：get_memory_manager 必须按 (agent, neuser, user, db_path) 作用域解析，
且默认 db_path 指向 agent 工作区标准路径——否则 API 统计永远读到全局单例而看不到
Agent 实例写入的真实记忆（dashboard 记忆恒 0 的根因）。"""
from pathlib import Path
import threading
from importlib import import_module

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[3]  # tests/unit/memory -> 项目根


@pytest.fixture(autouse=True)
def reset_factory(monkeypatch):
    """每个测试重置工厂注册表，避免单例/注册表跨测试残留。"""
    import neurova.cognitive_layers.memory_layer.manager as mgr
    from neurova.cognitive_layers.memory_layer import manager_registry as registry

    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_managers", {})
    monkeypatch.delitem(mgr.__dict__, "_default_manager", raising=False)
    yield


def _call_factory(*args, **kwargs):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    return mgr.get_memory_manager(*args, **kwargs)


def test_default_db_path_points_to_agent_workspace(monkeypatch):
    """无参工厂默认落到 default agent 工作区的 memory/memory.db（与 AgentConfig 一致）。

    锚点用解析器本身而非字面仓库路径：工作区根已可注入（测试期在 tmp），
    写死 agent_workspaces/default 会随注入点失效。
    """
    from neurova.core.agent_workspaces import get_agent_memory_db_path

    expected = get_agent_memory_db_path("default")
    mgr = _call_factory()
    p = Path(mgr._db_path)
    assert p == expected, p
    # 目录必须已创建（persist DB 与 db_path 同目录）
    assert p.parent.is_dir(), p.parent


def test_user_dict_extends_scope_fields(monkeypatch):
    """端点传 user 字典（get_current_user 结果）时按 user_id/neuser_id 落地，而非把 dict 当 user_id。"""
    mgr = _call_factory("default", {"user_id": "u7", "neuser_id": "n7"})
    assert mgr._user_id == "u7"
    assert mgr._neuser_id == "n7"


def test_same_scope_reuses_and_diff_scope_isolated(monkeypatch):
    mgr1 = _call_factory("default", "default")
    mgr2 = _call_factory("default", "default")
    assert mgr1 is mgr2, "同作用域必须复用实例（bus 统计连续）"

    mgr3 = _call_factory("kai", "default")
    assert mgr3 is not mgr1, "不同 agent 必须独立实例（三层隔离）"

    mgr4 = _call_factory("default", {"user_id": "u9", "neuser_id": "n9"})
    assert mgr4 is not mgr1, "不同用户必须独立实例（三层隔离）"


def test_explicit_db_path_still_respected(monkeypatch, tmp_path):
    """显式传入 db_path 时不得被默认路径解析覆盖。"""
    db = tmp_path / "custom.db"
    mgr = _call_factory("default", "default", db_path=str(db))
    assert mgr._db_path == str(db)


class _FactoryProbe:
    def __init__(self, **kwargs):
        self.kwargs = kwargs


def test_facade_registry_rebinding_still_controls_factory(monkeypatch, tmp_path):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    managers = {}
    monkeypatch.setattr(mgr, "_managers", managers)
    mgr._default_manager = None
    monkeypatch.setattr(mgr, "_manager_lock", threading.RLock())
    monkeypatch.setattr(mgr, "MemoryManager", _FactoryProbe)
    dbPath = str(tmp_path / "facade-probe.db")

    created = _call_factory("agent_probe", "user_probe", db_path=dbPath)

    assert created.kwargs["agent_id"] == "agent_probe"
    assert managers[("agent_probe", "default", "user_probe", dbPath)] is created
    assert mgr._default_manager is created


def test_registry_owner_rebinding_still_controls_factory(monkeypatch, tmp_path):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    registry = import_module("neurova.cognitive_layers.memory_layer.manager_registry")
    managers = {}
    for symbolName in ("_managers", "_manager_lock"):
        monkeypatch.setattr(mgr, symbolName, mgr._LEGACY_SYMBOL_ORIGINALS[symbolName])
    monkeypatch.delitem(mgr.__dict__, "_default_manager", raising=False)
    monkeypatch.setattr(registry, "_managers", managers)
    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_manager_lock", threading.RLock())
    monkeypatch.setattr(mgr, "MemoryManager", _FactoryProbe)
    dbPath = str(tmp_path / "owner-probe.db")

    created = _call_factory("agent_probe", "user_probe", db_path=dbPath)

    assert created.kwargs["agent_id"] == "agent_probe"
    assert managers[("agent_probe", "default", "user_probe", dbPath)] is created
    assert registry._default_manager is created


def test_factory_without_facade_override_keeps_single_owner(monkeypatch, tmp_path):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    registry = import_module("neurova.cognitive_layers.memory_layer.manager_registry")
    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_managers", {})
    monkeypatch.delitem(mgr.__dict__, "_default_manager", raising=False)
    monkeypatch.setattr(mgr, "MemoryManager", _FactoryProbe)

    created = _call_factory("agent_probe", "user_probe", db_path=str(tmp_path / "single-owner.db"))

    assert registry._default_manager is created
    assert mgr._default_manager is created
    assert "_default_manager" not in mgr.__dict__


def test_facade_explicit_none_never_creates_second_owner(monkeypatch, tmp_path):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    registry = import_module("neurova.cognitive_layers.memory_layer.manager_registry")
    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_managers", {})
    mgr._default_manager = None
    monkeypatch.setattr(mgr, "MemoryManager", _FactoryProbe)

    first = _call_factory("agent_probe", "user_probe", db_path=str(tmp_path / "none-first.db"))

    assert registry._default_manager is first
    assert mgr._default_manager is first
    assert "_default_manager" not in mgr.__dict__

    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_managers", {})
    second = _call_factory("agent_probe", "user_probe", db_path=str(tmp_path / "none-second.db"))

    assert registry._default_manager is second
    assert mgr._default_manager is second
    assert "_default_manager" not in mgr.__dict__


def test_facade_non_none_override_is_preserved_while_owner_initializes(monkeypatch, tmp_path):
    import neurova.cognitive_layers.memory_layer.manager as mgr

    registry = import_module("neurova.cognitive_layers.memory_layer.manager_registry")
    override = object()
    monkeypatch.setattr(registry, "_default_manager", None)
    monkeypatch.setattr(registry, "_managers", {})
    monkeypatch.setattr(mgr, "_default_manager", override)
    monkeypatch.setattr(mgr, "MemoryManager", _FactoryProbe)

    created = _call_factory("agent_probe", "user_probe", db_path=str(tmp_path / "override.db"))

    assert mgr._default_manager is override
    assert registry._default_manager is created
