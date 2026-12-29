"""`matrix models` asks the provider with the key the gateway would use.

The gateway takes a provider's key from its environment variable over the
config, and treats a ``YOUR_..._API_KEY`` placeholder as unset
(runtime/config/validation.py). The command read the config first, so with
the example config copied and the real key exported it sent the placeholder
and reported the provider unreachable. No provider is called here.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import cli.models as models
from runtime.models.catalog import Listing
from runtime.models.providers import resolve


@pytest.fixture
def asked(tmp_path, monkeypatch):
    calls = []

    def list_models(spec, *, api_key="", base_url=""):
        calls.append((spec.key, api_key))
        return Listing(("model-b", "model-a"), True, "ok")

    import runtime.models.catalog as catalog
    monkeypatch.setattr(catalog, "list_models", list_models)
    monkeypatch.setattr(models, "CONFIG_FILE", tmp_path / "matrix.config.json")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return calls


def _write(config):
    models.CONFIG_FILE.write_text(json.dumps(config))


def _run(**kw):
    args = SimpleNamespace(check=False, set=None, latest=False, all=False)
    for k, v in kw.items():
        setattr(args, k, v)
    with pytest.raises(SystemExit):
        models.cmd_models(args)


_PLACEHOLDER = {"model": {"provider": "anthropic", "providers": {
    "anthropic": {"api_key": "YOUR_ANTHROPIC_API_KEY", "model": "model-a"}}}}


def test_the_environment_key_wins_over_the_config(asked, monkeypatch):
    _write({"model": {"provider": "anthropic", "providers": {
        "anthropic": {"api_key": "sk-from-file", "model": "model-a"}}}})
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env")
    _run()
    assert asked == [("anthropic", "sk-from-env")]


def test_a_placeholder_is_never_sent(asked, monkeypatch):
    _write(_PLACEHOLDER)
    _run()
    assert asked == [("anthropic", "")]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env")
    _run()
    assert asked[-1] == ("anthropic", "sk-from-env")


def test_a_real_configured_key_is_used_when_the_environment_has_none(asked):
    _write({"model": {"provider": "anthropic", "providers": {
        "anthropic": {"api_key": "sk-from-file", "model": "model-a"}}}})
    _run()
    assert asked == [("anthropic", "sk-from-file")]


def test_a_provider_with_no_variable_keeps_its_configured_key():
    ollama = resolve("ollama")
    assert not ollama.env_var
    assert models._key_for(ollama, {"api_key": "tok"}, env={}) == "tok"
    assert models._key_for(ollama, {}, env={}) == ""


def test_blank_environment_values_fall_back_to_the_config():
    spec = resolve("anthropic")
    assert models._key_for(spec, {"api_key": "sk-file"}, env={"ANTHROPIC_API_KEY": "  "}) == "sk-file"
