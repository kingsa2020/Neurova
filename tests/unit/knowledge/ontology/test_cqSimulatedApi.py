# -*- coding: utf-8 -*-
"""25-CQ 模拟矩阵 admin 读面：临时域、全 measured、绝不写生产。"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from neurova.api.endpoints.knowledge_observability import getSimulatedCqMatrix


def testSimulatedCqMatrixReturnsTwentyFiveMeasuredRows():
    result = getSimulatedCqMatrix({
        "role": "admin", "username": "root", "tenant_id": "default",
    })

    data = result["data"]
    assert data["simulated"] is True
    assert data["caseCount"] == 25 and data["passed"] == 25
    assert len(data["items"]) == 25
    assert all(item["accuracyState"] == "measured" for item in data["items"])
    assert all(item["accuracy"] == 1.0 for item in data["items"])


def testSimulatedCqMatrixIsAdminOnly():
    with pytest.raises(HTTPException) as exc:
        getSimulatedCqMatrix({"role": "user"})

    assert exc.value.status_code == 403
