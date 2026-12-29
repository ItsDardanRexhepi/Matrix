"""`matrix gateway start --port N` starts the gateway on N, and the CLI then
looks for it there.

The flag was parsed and dropped: the gateway came up on the config's port,
while nothing said so. It is handed to the gateway as PORT, the variable
gateway/server.py's _apply_env_overrides reads first, and recorded beside the
PID so that `status`, `health` and `restart` reach the gateway that is
running. Without a recorded port the CLI reads what the gateway reads:
MATRIX_HOST and PORT / MATRIX_PORT over the config.

No gateway is started: subprocess.Popen is replaced by a recorder.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

import cli.gateway as gw
import cli.info as info


class _Proc:
    pid = os.getpid()  # alive, so _read_pid keeps it

    def poll(self):
        return None


@pytest.fixture
def home(tmp_path, monkeypatch):
    config = tmp_path / "matrix.config.json"
    config.write_text(json.dumps({"gateway": {"host": "0.0.0.0", "port": 18790}}))
    monkeypatch.setattr(gw, "HOME_DIR", tmp_path)
    monkeypatch.setattr(gw, "CONFIG_FILE", config)
    monkeypatch.setattr(gw, "PID_FILE", tmp_path / "data" / "gateway.pid")
    monkeypatch.setattr(gw, "LOG_FILE", tmp_path / "data" / "gateway.log")
    monkeypatch.setattr(gw, "PORT_FILE", tmp_path / "data" / "gateway.port")
    monkeypatch.setattr(info, "CONFIG_FILE", config)
    monkeypatch.setattr(gw.time, "sleep", lambda _s: None)
    for name in ("PORT", "MATRIX_PORT", "MATRIX_HOST"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def started(monkeypatch):
    calls = []

    def popen(command, **kwargs):
        calls.append(kwargs)
        return _Proc()

    monkeypatch.setattr(gw.subprocess, "Popen", popen)
    return calls


def _start(**kw):
    args = SimpleNamespace(daemon=True, port=None, verbose=False)
    for k, v in kw.items():
        setattr(args, k, v)
    gw.cmd_start(args)


def test_the_port_flag_reaches_the_gateway(home, started, capsys):
    _start(port=9123)
    assert started[0]["env"]["PORT"] == "9123"
    assert "http://0.0.0.0:9123" in capsys.readouterr().out
    assert gw.PORT_FILE.read_text() == "9123"


def test_without_the_flag_the_gateway_gets_no_port_of_ours(home, started, monkeypatch):
    _start()
    assert "PORT" not in started[0]["env"]
    assert not gw.PORT_FILE.exists()


def test_the_foreground_start_hands_over_the_port_too(home, started, monkeypatch):
    # The foreground loop reads the child's stderr until it exits; end it at once.
    class _Done(_Proc):
        stderr = None
        returncode = 0
        def poll(self):
            return 0 if started else None

    monkeypatch.setattr(gw.subprocess, "Popen",
                        lambda command, **kw: started.append(kw) or _Done())
    with pytest.raises(SystemExit):  # the stand-in "exits" during the start check
        _start(daemon=False, port=9200)
    assert started[0]["env"]["PORT"] == "9200"


def test_status_looks_where_the_gateway_was_started(home, started, monkeypatch, capsys):
    _start(port=9123)
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        raise OSError("not listening")

    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    capsys.readouterr()
    gw.cmd_status(SimpleNamespace())
    assert asked == ["http://localhost:9123/health"]
    assert "http://0.0.0.0:9123" in capsys.readouterr().out

    asked.clear()
    with pytest.raises(SystemExit):
        info.cmd_health(SimpleNamespace())
    assert asked == ["http://localhost:9123/health"]


def test_a_recorded_port_is_forgotten_once_the_gateway_is_gone(home, started):
    _start(port=9123)
    gw.PID_FILE.write_text("999999999")  # no such process
    assert gw._get_host_port() == ("0.0.0.0", 18790)


def test_restart_keeps_the_port_it_was_started_on(home, started, monkeypatch):
    _start(port=9123)
    monkeypatch.setattr(gw, "cmd_stop", lambda args: gw._remove_pid())
    from cli import build_parser
    args = build_parser().parse_args(["gateway", "restart"])
    args.func(args)
    assert started[-1]["env"]["PORT"] == "9123"


def test_the_environment_is_read_as_the_gateway_reads_it(home):
    assert gw._get_host_port({}) == ("0.0.0.0", 18790)
    assert gw._get_host_port({"MATRIX_PORT": "9001"}) == ("0.0.0.0", 9001)
    # PORT wins over MATRIX_PORT, as in gateway/server.py.
    assert gw._get_host_port({"PORT": "9002", "MATRIX_PORT": "9001"})[1] == 9002
    # A value that is not a number is ignored there, and here.
    assert gw._get_host_port({"PORT": "eighty"})[1] == 18790
    assert gw._get_host_port({"MATRIX_HOST": "127.0.0.1"})[0] == "127.0.0.1"


def test_the_health_address_names_a_host_that_answers():
    assert gw._health_url("0.0.0.0", 1) == "http://localhost:1/health"
    assert gw._health_url("::", 1) == "http://localhost:1/health"
    assert gw._health_url("127.0.0.1", 2) == "http://127.0.0.1:2/health"
    assert gw._health_url("::1", 3) == "http://[::1]:3/health"


def test_the_gateway_reads_port_first():
    """The variable --port is handed over as is the one the gateway reads first."""
    import ast
    from pathlib import Path

    source = (Path(gw.__file__).resolve().parents[1] / "gateway" / "server.py").read_text()
    fn = next(n for n in ast.walk(ast.parse(source))
              if isinstance(n, ast.FunctionDef) and n.name == "_apply_env_overrides")
    text = ast.get_source_segment(source, fn)
    assert 'os.environ.get("PORT") or os.environ.get("MATRIX_PORT")' in text


class _Answer:
    status = 200

    def __init__(self, body):
        self._body = json.dumps(body).encode()

    def read(self):
        return self._body


def test_no_uptime_is_shown_that_health_does_not_send(home, started, monkeypatch, capsys):
    """/health carries no uptime_seconds (gateway/server.py handle_health), and
    both commands printed "0h 0m" for it."""
    import urllib.request
    health = {"status": "ok", "agents": ["neo", "trinity"], "model_provider": "ollama", "models": {}}
    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout: _Answer(health))
    _start()
    capsys.readouterr()
    gw.cmd_status(SimpleNamespace())
    info.cmd_health(SimpleNamespace())
    out = capsys.readouterr().out
    assert "0h 0m" not in out
    assert "Up" not in out
    assert "ollama" in out and "neo, trinity" in out

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda url, timeout: _Answer({**health, "uptime_seconds": 3725.0}))
    info.cmd_health(SimpleNamespace())
    assert "1h 2m" in capsys.readouterr().out

