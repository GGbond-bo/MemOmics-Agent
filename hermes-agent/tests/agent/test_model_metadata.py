"""Context-window resolution through an unrecognized proxy, fully offline."""

from unittest.mock import Mock

import pytest

from agent import model_metadata as metadata
from agent import models_dev


GATEWAY = "https://private-gateway.invalid/v1"
MODEL = "fixture-model"


@pytest.fixture
def probes(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    endpoint = Mock(return_value={})
    ollama = Mock(return_value=None)
    catalog = Mock(return_value={
        "deepseek": {"models": {MODEL: {"limit": {"context": 654321}}}},
    })
    monkeypatch.setattr(metadata, "fetch_endpoint_model_metadata", endpoint)
    monkeypatch.setattr(metadata, "_query_ollama_api_show", ollama)
    monkeypatch.setattr(models_dev, "fetch_models_dev", catalog)
    monkeypatch.setattr(metadata, "fetch_model_metadata", pytest.fail)
    return endpoint, ollama, catalog


def test_custom_gateway_checks_each_source_only_once(probes):
    endpoint, ollama, catalog = probes
    result = metadata.get_model_context_length(MODEL, GATEWAY, provider="deepseek")
    assert result == 654321
    endpoint.assert_called_once()
    ollama.assert_called_once()
    catalog.assert_called_once_with()


def test_known_gateway_still_infers_provider_from_url(probes):
    endpoint, ollama, catalog = probes
    result = metadata.get_model_context_length(
        MODEL, "https://dcsapi.dcs.cloud/v1", provider="openai",
    )
    assert result == 654321
    endpoint.assert_not_called()
    ollama.assert_not_called()
    catalog.assert_called_once_with()


@pytest.mark.parametrize("failure", [False, True])
def test_miss_or_unavailable_registry_uses_catalog_then_default(probes, monkeypatch, failure):
    endpoint, ollama, catalog = probes
    monkeypatch.setattr(metadata, "DEFAULT_CONTEXT_LENGTHS", {"example": 5000, "example-v2": 9000})
    if failure:
        catalog.side_effect = OSError("offline")
    for name, expected in (("example-v2-pro", 9000), ("unlisted", metadata.DEFAULT_FALLBACK_CONTEXT)):
        assert metadata.get_model_context_length(name, GATEWAY, provider="deepseek") == expected
    assert endpoint.call_count == ollama.call_count == catalog.call_count == 2


@pytest.mark.parametrize("url", [GATEWAY, "https://api.minimax.io/v1"])
@pytest.mark.parametrize("reported,expected", [(8000, 16000), (32000, 32000)])
def test_minimax_catalog_is_a_floor_for_registry_values(probes, monkeypatch, url, reported, expected):
    monkeypatch.setattr(metadata, "DEFAULT_CONTEXT_LENGTHS", {"minimax-m3": 16000})
    lookup = Mock(return_value=reported)
    monkeypatch.setattr(models_dev, "lookup_models_dev_context", lookup)
    assert metadata.get_model_context_length("MiniMax-M3", url, provider="minimax") == expected
    lookup.assert_called_once_with("minimax", "MiniMax-M3")


def test_override_and_cache_precede_endpoint_probes(probes):
    metadata.save_context_length(MODEL, GATEWAY, 5000)
    args = dict(model=MODEL, base_url=GATEWAY, provider="deepseek")
    custom = [{"base_url": GATEWAY, "models": {MODEL: {"context_length": 6000}}}]
    assert metadata.get_model_context_length(**args, custom_providers=custom, config_context_length=7000) == 7000
    assert metadata.get_model_context_length(**args, custom_providers=custom) == 6000
    assert metadata.get_model_context_length(**args) == 5000
    for probe in probes:
        probe.assert_not_called()


def test_endpoint_metadata_wins_before_registry(probes):
    endpoint, ollama, catalog = probes
    endpoint.return_value = {MODEL: {"context_length": 10000}}
    assert metadata.get_model_context_length(MODEL, GATEWAY, provider="deepseek") == 10000
    endpoint.assert_called_once()
    ollama.assert_not_called()
    catalog.assert_not_called()


def test_local_server_is_probed_once_before_catalog(probes, monkeypatch):
    endpoint, ollama, catalog = probes
    local = Mock(return_value=None)
    monkeypatch.setattr(metadata, "_query_local_context_length", local)
    result = metadata.get_model_context_length(MODEL, "http://127.0.0.1:9898/v1", provider="deepseek")
    assert result == 654321
    endpoint.assert_called_once()
    ollama.assert_called_once()
    local.assert_called_once()
    catalog.assert_called_once_with()
