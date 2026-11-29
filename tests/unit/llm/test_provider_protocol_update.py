import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from neurova.llm.provider_manager import LLMProviderManager, ProviderConfig


@pytest.fixture
def manager(tmp_path):
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(LLMProviderManager, "__init__", lambda self, **kwargs: None)
        instance = LLMProviderManager.__new__(LLMProviderManager)
        instance._providers = {}
        instance._default_provider_id = None
        instance._config_lock = threading.RLock()
        instance._config_path = tmp_path / "providers.json"
        yield instance


def add_provider(manager: LLMProviderManager) -> ProviderConfig:
    provider = ProviderConfig(
        id="custom-gemini",
        name="Custom Gemini",
        provider="gemini",
        base_url="https://example.com/v1",
        models=[],
        enabled=True,
    )
    manager._providers[provider.id] = provider
    return provider


def test_manager_updates_and_persists_provider_protocol(manager):
    add_provider(manager)
    manager._provider_instances = {"custom-gemini": object()}

    assert manager.update_provider("custom-gemini", provider_type="anthropic") is True

    assert manager.get_provider("custom-gemini").provider == "anthropic"
    assert "custom-gemini" not in manager._provider_instances
    saved = json.loads(manager._config_path.read_text(encoding="utf-8"))
    assert saved["providers"][0]["provider"] == "anthropic"


def test_manager_keeps_legacy_positional_arguments(manager):
    provider = add_provider(manager)
    provider.api_key = "old-key"

    assert manager.update_provider("custom-gemini", "Renamed", "new-key") is True

    assert provider.name == "Renamed"
    assert provider.api_key == "new-key"
    assert provider.provider == "gemini"


def test_manager_none_protocol_keeps_existing_value(manager):
    add_provider(manager)

    assert manager.update_provider("custom-gemini", provider_type=None) is True

    assert manager.get_provider("custom-gemini").provider == "gemini"


def test_provider_endpoint_forwards_protocol_and_refreshes_runtime(manager):
    from neurova.api.endpoints.provider import UpdateProviderRequest, update_provider

    add_provider(manager)
    request = SimpleNamespace(state=SimpleNamespace(request_id="protocol-update"))
    body = UpdateProviderRequest(provider_type="anthropic")

    with patch("neurova.api.endpoints.provider._get_provider_manager", return_value=manager), patch(
        "neurova.api.endpoints.provider._refreshRuntimeProviderClients"
    ) as refresh:
        result = asyncio.run(update_provider(request, "custom-gemini", body, current_user=None))

    assert result.provider_type == "anthropic"
    assert manager.get_provider("custom-gemini").provider == "anthropic"
    refresh.assert_called_once_with("custom-gemini")
