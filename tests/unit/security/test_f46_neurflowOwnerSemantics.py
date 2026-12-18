# -*- coding: utf-8 -*-
"""F-46：neurflow 空/default 属主共享口径收口（执行记录/SSE/工作流归属字段/自定义节点）。

根因：
- `_ensure_execution_owned` 把 `owner` 为空或 `"default"` 一律视为共享，任意登录用户可读/恢复/
  改断点/取变量；
- `stream_execution_events._executionVisible` 对空 owner 同样放行任意登录用户；
- `_check_ownership_fields` 对 user_id 为 ""/"default" 的非 admin 跳过 Agent 归属校验；
- `_custom_node_writable_or_404` 把空 `created_by` 回落成 `"default"`，user_id="default" 可改无主节点。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException


def testExecutionOwnerEmptyOrDefaultIsNotShared():
    from neurova.api.endpoints import neurflow_api as nf

    for owner in ("", "default"):
        execution = SimpleNamespace(user_id=owner)
        # admin 全量
        nf._ensure_execution_owned(execution, {"user_id": "root", "role": "admin"})
        # 非属主不能因空/default 被共享放行
        with pytest.raises(HTTPException) as exc:
            nf._ensure_execution_owned(execution, {"user_id": "bob", "role": "user"})
        assert exc.value.status_code == 404, f"owner={owner!r} 仍被当作共享放行"

    # 属主本人按 owner 匹配放行
    nf._ensure_execution_owned(SimpleNamespace(user_id="alice"), {"user_id": "alice", "role": "user"})


def testExecutionVisiblePredicateSingleSource():
    from neurova.api.endpoints import neurflow_api as nf

    assert nf._executionVisibleTo(SimpleNamespace(user_id=""), {"user_id": "bob", "role": "user"}) is False
    assert nf._executionVisibleTo(SimpleNamespace(user_id="default"), {"user_id": "bob", "role": "user"}) is False
    assert nf._executionVisibleTo(SimpleNamespace(user_id="bob"), {"user_id": "bob", "role": "user"}) is True
    assert nf._executionVisibleTo(SimpleNamespace(user_id=""), {"user_id": "root", "role": "admin"}) is True


def testWorkflowWriteRejectsEmptyOwnerForDefaultUser():
    from neurova.api.endpoints import neurflow_api as nf

    storage = SimpleNamespace(
        get_workflow=lambda *a, **k: SimpleNamespace(user_id="")
    )
    with pytest.raises(HTTPException) as exc:
        nf._owned_workflow_or_404(
            storage, "wf_x", {"user_id": "default", "role": "user"}, writable=True
        )
    assert exc.value.status_code == 404


def testWorkflowAgentOwnershipCheckDoesNotBypassDefaultUser(monkeypatch):
    from neurova.api.endpoints import neurflow_api as nf

    monkeypatch.setattr(nf, "_is_project_member", lambda *a, **k: False)
    workflow = SimpleNamespace(project_id=None, agent_id="someone-agent")
    with pytest.raises(HTTPException) as exc:
        nf._check_ownership_fields(workflow, {"user_id": "default", "role": "user"})
    assert exc.value.status_code == 400


def testCustomNodeEmptyCreatorNotOwnedByDefaultUser():
    from neurova.api.endpoints import neurflow_api as nf

    service = SimpleNamespace(
        get_node=lambda node_type: SimpleNamespace(source="custom", created_by=""),
        is_registered=lambda node_type: True,
    )
    with pytest.raises(HTTPException) as exc:
        nf._custom_node_writable_or_404(service, "custom:x", {"user_id": "default", "role": "user"})
    assert exc.value.status_code == 404
