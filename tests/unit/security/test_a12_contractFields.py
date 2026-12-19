# -*- coding: utf-8 -*-
"""A12：前后端字段契约（console permission_mode / budget amount 等）后端判据。"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import HTTPException

from neurova.api.endpoints import console
from neurova.api.endpoints.console import ChatRequest
from neurova.api.endpoints.console_chat import _buildChatMetadata
from neurova.models.cost_budget import BudgetConfig, BudgetScope, BudgetService


def testConsoleChatRequestKeepsPermissionModeAndBuildsMetadata():
    body = ChatRequest(message="hi", permission_mode="plan")
    assert body.permission_mode == "plan"
    metadata = _buildChatMetadata(body, {"tenant_id": "t1"}, "u1")
    assert metadata.get("permission_mode") == "plan"


def testConsolePermissionModeValidatedAndCarriedAcrossResumePayload():
    with pytest.raises(HTTPException) as ei:
        console._validatedPermissionMode("nuclear")
    assert ei.value.status_code == 422
    assert console._validatedPermissionMode(" Plan ") == "plan"
    body = ChatRequest(message="hi", permission_mode="plan")
    payload = console._turnResumePayload(body, "s1", "a1")
    assert payload.get("permission_mode") == "plan"


def testBudgetStatusesExposeAmountAndActiveFlag():
    service = BudgetService()
    service.initialize()
    config = BudgetConfig(
        scope=BudgetScope.HOURLY,
        identifier="agent_a12",
        amount=Decimal("10.00"),
        period_start=datetime.now(),
        period_end=datetime.now() + timedelta(hours=1),
    )
    service.manager.register_budget(config)
    service.record_llm_call_cost(
        agent_id="agent_a12", provider="openai", model="gpt-4", cost=Decimal("2.00")
    )
    allStatus = service.get_all_budget_statuses()["hourly:agent_a12"]
    assert allStatus["amount"] == 10.0
    assert allStatus["is_active"] is True
    agentStatus = service.get_agent_budget_status("agent_a12")["hourly"]
    assert agentStatus["amount"] == 10.0
    assert agentStatus["is_active"] is True
