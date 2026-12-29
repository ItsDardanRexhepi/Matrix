"""`matrix config` hides every setting the platform calls a secret.

It hid a value only when its name held "key", "secret", "password" or
"private", so the Telegram bot token, the Twilio auth tokens, the Twitter
access token, the SMTP password (`smtp_pass`) and the Discord and Slack
webhook URLs were printed in the clear. It now also hides whatever
runtime/config/validation.py's is_secret_shaped names, which is derived from
the same leaf names the production config check strips.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import cli.info as info
from runtime.config.validation import secret_shaped_paths

_EXAMPLE = Path(__file__).resolve().parents[1] / "matrix.config.json.example"


def _get(config, path):
    node = config
    for part in path.split("."):
        node = node[part]
    return node


def test_every_secret_in_the_example_config_is_hidden():
    config = json.loads(_EXAMPLE.read_text())
    shown = info.redact_config(config)
    paths = [p for p in secret_shaped_paths(config) if _get(config, p)]
    assert len(paths) > 20, "the census found too little to mean anything"
    leaked = [p for p in paths if _get(shown, p) != "***"]
    assert leaked == []


def test_the_ones_that_used_to_leak_are_hidden():
    config = {
        "notifications": {
            "telegram": {"bot_token": "123:abc", "chat_id": "42"},
            "sms": {"auth_token": "tw", "account_sid": "AC1"},
            "email": {"smtp_pass": "hunter2", "smtp_user": "me@example.com"},
            "slack": {"webhook_url": "https://hooks.example/T/B/X"},
            "webhook": {"bearer_token": "b"},
        },
        "social": {"twitter": {"access_token": "t"}},
    }
    shown = info.redact_config(config)
    n = shown["notifications"]
    assert n["telegram"] == {"bot_token": "***", "chat_id": "42"}
    assert n["sms"] == {"auth_token": "***", "account_sid": "***"}
    assert n["email"] == {"smtp_pass": "***", "smtp_user": "me@example.com"}
    assert n["slack"]["webhook_url"] == "***"
    assert n["webhook"]["bearer_token"] == "***"
    assert shown["social"]["twitter"]["access_token"] == "***"


def test_what_was_hidden_before_still_is_and_ordinary_settings_are_not():
    config = {
        "gateway": {"api_key": "k", "port": 18790, "host": "0.0.0.0"},
        "notifications": {"ios_push": {"key_id": "ABC"}},
        "blockchain": {"paymaster_private_key": "0xabc", "network": "base-sepolia"},
        "services": {"defi": {"reward_token": "USDC"}},
        "keys": ["a", "b"],
        "empty": {"api_key": ""},
    }
    shown = info.redact_config(config)
    assert shown["gateway"] == {"api_key": "***", "port": 18790, "host": "0.0.0.0"}
    assert shown["notifications"]["ios_push"]["key_id"] == "***"
    assert shown["blockchain"] == {"paymaster_private_key": "***", "network": "base-sepolia"}
    assert shown["services"]["defi"]["reward_token"] == "USDC"
    assert shown["keys"] == "***"
    assert shown["empty"]["api_key"] == ""


def test_the_command_prints_the_hidden_config(tmp_path, monkeypatch, capsys):
    path = tmp_path / "matrix.config.json"
    path.write_text(json.dumps({"notifications": {"telegram": {"bot_token": "123:abc"}}}))
    monkeypatch.setattr(info, "CONFIG_FILE", path)
    info.cmd_config(SimpleNamespace())
    out = capsys.readouterr().out
    assert "123:abc" not in out
    assert json.loads(out) == {"notifications": {"telegram": {"bot_token": "***"}}}
