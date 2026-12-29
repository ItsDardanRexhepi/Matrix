"""The Python SDK (sdk/client.py) returns what its methods document.

The sync methods (chat, health, ...) wrap the async ones with ``_run``.
Called where an event loop already runs, as in a Jupyter notebook, ``_run``
handed back the loop's ``run_in_executor`` future, so ``client.chat()``
returned an ``asyncio.Future`` instead of a ChatResponse. A non-200 answer
raised a bare ``Exception``; it is now MatrixAPIError, still an Exception,
with the status. The stream reader now also takes CRLF line ends.

aiohttp, which the client imports per request, is replaced by a recorder in
sys.modules, so these run whether or not aiohttp is installed.
"""
from __future__ import annotations

import asyncio
import json
import sys
import types

import pytest

from sdk import MatrixAPIError, MatrixClient
from sdk.client import ChatResponse, HealthStatus


class _Resp:
    def __init__(self, status, body, lines=()):
        self.status = status
        self._body = body
        self.content = _Lines(lines)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return json.loads(self._body)

    async def text(self):
        return self._body


class _Lines:
    def __init__(self, lines):
        self._lines = list(lines)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._lines:
            raise StopAsyncIteration
        return self._lines.pop(0)


def _fake_aiohttp(routes):
    """An aiohttp stand-in whose ClientSession answers from *routes*:
    (method, path) -> _Resp."""
    class ClientSession:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def _answer(self, method, url, **kw):
            path = url.split("//", 1)[1].split("/", 1)[1]
            return routes[(method, "/" + path)]

        def get(self, url, **kw):
            return self._answer("GET", url, **kw)

        def post(self, url, **kw):
            return self._answer("POST", url, **kw)

    return types.SimpleNamespace(ClientSession=ClientSession)


@pytest.fixture
def gateway(monkeypatch):
    routes = {
        ("POST", "/chat"): _Resp(200, json.dumps({
            "response": "hello", "agent": "trinity", "session_id": "s1",
            "tool_calls": [], "provider": "ollama"})),
        ("GET", "/health"): _Resp(200, json.dumps({
            "status": "ok", "agents": ["trinity"], "model_provider": "ollama", "models": {}})),
        ("GET", "/status"): _Resp(401, '{"error": "unauthorized"}'),
    }
    monkeypatch.setitem(sys.modules, "aiohttp", _fake_aiohttp(routes))
    return routes


def test_the_sync_methods_return_their_results_outside_a_loop(gateway):
    client = MatrixClient("http://gw")
    response = client.chat("hi")
    assert isinstance(response, ChatResponse) and response.text == "hello"
    assert isinstance(client.health(), HealthStatus)


def test_the_sync_methods_return_their_results_inside_a_running_loop(gateway):
    client = MatrixClient("http://gw")

    async def notebook_cell():
        return client.chat("hi"), client.health()

    response, health = asyncio.run(notebook_cell())
    assert isinstance(response, ChatResponse), type(response)
    assert response.text == "hello"
    assert health.status == "ok"


def test_a_refusal_is_a_matrix_api_error_with_its_status(gateway):
    client = MatrixClient("http://gw")
    with pytest.raises(MatrixAPIError) as caught:
        client.status()
    assert caught.value.status == 401
    assert str(caught.value) == 'HTTP 401: {"error": "unauthorized"}'
    assert isinstance(caught.value, Exception)

    async def in_a_loop():
        return client.status()

    with pytest.raises(MatrixAPIError):
        asyncio.run(in_a_loop())


def test_the_stream_reads_crlf_lines(gateway):
    gateway[("POST", "/chat/stream")] = _Resp(200, "", lines=[
        b"event: start\r\n", b'data: {"session_id": "s1"}\r\n', b"\r\n",
        b"event: token\r\n", b'data: {"text": "hel"}\r\n', b"\r\n",
        b"event: token\r\n", b'data: {"text": "lo"}\r\n', b"\r\n",
        b"event: done\r\n", b"data: {}\r\n", b"\r\n",
    ])

    async def collect():
        return [t async for t in MatrixClient("http://gw").astream_chat("hi")]

    assert asyncio.run(collect()) == ["hel", "lo"]


def test_a_stream_error_frame_raises(gateway):
    gateway[("POST", "/chat/stream")] = _Resp(200, "", lines=[
        b"event: error\n", b'data: {"error": "model unavailable", "status": 503}\n', b"\n",
    ])

    async def collect():
        return [t async for t in MatrixClient("http://gw").astream_chat("hi")]

    with pytest.raises(RuntimeError, match="model unavailable"):
        asyncio.run(collect())
