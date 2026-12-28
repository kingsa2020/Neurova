# -*- coding: utf-8 -*-
"""S4（凭据池方案 §7.4）：租户级在飞/重试份额（默认不限，零回归）。

契约：
- NEUROVA_LLM_TENANT_MAX_INFLIGHT=0（缺省）时租户闸恒放行
- 设上限后单租户超额被拒、他租户不受影响
- 用量适配位：provider_usage_adapters 已有拉取面不重复造（只验接线存在）
"""
from __future__ import annotations

import pytest

from neurova.llm.resilience import TenantShares, getSharedTenantShares, resetTenantShares


@pytest.fixture(autouse=True)
def _reset():
    resetTenantShares()
    yield
    resetTenantShares()


class TestTenantShares:
    def test_default_unlimited(self):
        shares = TenantShares()
        assert shares.tryAcquireInflight("tenant-a") is True
        assert shares.tryAcquireInflight("tenant-a") is True

    def test_per_tenant_cap_isolated(self):
        shares = TenantShares(max_inflight_per_tenant=1)
        assert shares.tryAcquireInflight("tenant-a") is True
        assert shares.tryAcquireInflight("tenant-a") is False
        assert shares.tryAcquireInflight("tenant-b") is True
        shares.releaseInflight("tenant-a")
        assert shares.tryAcquireInflight("tenant-a") is True

    def test_retry_share_consumption(self):
        shares = TenantShares(max_retries_per_tenant_per_min=2)
        assert shares.tryConsumeRetry("tenant-a") is True
        assert shares.tryConsumeRetry("tenant-a") is True
        assert shares.tryConsumeRetry("tenant-a") is False
        assert shares.tryConsumeRetry("tenant-b") is True

    def test_env_cap_read(self, monkeypatch):
        monkeypatch.setenv("NEUROVA_LLM_TENANT_MAX_INFLIGHT", "1")
        shares = getSharedTenantShares()
        assert shares.tryAcquireInflight("t1") is True
        assert shares.tryAcquireInflight("t1") is False


class TestUsageAdapterWiring:
    def test_usage_adapters_module_exists(self):
        import neurova.llm.provider_usage_adapters as m

        assert callable(getattr(m, "sync_provider_usage", None))
        assert callable(getattr(m, "sync_provider_usage_for_user", None))
