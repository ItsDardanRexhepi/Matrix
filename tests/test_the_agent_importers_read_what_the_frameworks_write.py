"""The agent importers (migration/migrate.py) read the files each framework
actually writes, and write imported agents only where they belong.

Each source project below is laid out the way the framework's own tooling
or documentation lays it out, and the test runs the importer end to end
(run_import, as ``python3 -m migration.migrate`` does) into a scratch
workspace, then reads what was written.

What used to go wrong, by test:

* LangChain: every call with "tool" in its name was taken for a tool, so
  ``load_tools([...])`` and ``create_tool_calling_agent(...)`` became tools
  while the names inside ``load_tools`` and ``Tool(name=...)`` were dropped;
* CrewAI: CrewAI's own ``config/agents.yaml`` (a mapping of name -> role, goal,
  backstory) was not read at all, ``tools=[SerperDevTool()]`` was written as
  ``<ast.Call object ...>``, and a CrewAI project that imports LangChain was
  detected as LangChain;
* OpenAI: the list response of ``GET /v1/assistants`` as saved was not read,
  and ``fetch_from_api`` answered a refused key with ``[]``;
* every importer: an agent whose name was "neo" (or "../x") replaced Neo's
  prompt (or wrote outside the workspace), two agents of one name overwrote
  each other, and a path with no agents in it "imported" a stand-in agent.
"""
from __future__ import annotations

import asyncio
import io
import json
import urllib.error
from pathlib import Path

import pytest

from migration.migrate import detect_framework, run_import


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _agent(workspace: Path, name: str) -> dict:
    agent_dir = workspace / "agents" / name
    tools_file = agent_dir / "tools.json"
    return {
        "identity": (agent_dir / "identity.md").read_text(encoding="utf-8"),
        "tools": json.loads(tools_file.read_text()) if tools_file.exists() else [],
        "meta": json.loads((agent_dir / "import_meta.json").read_text()),
    }


def _names(tools: list[dict]) -> list[str]:
    return [t["name"] for t in tools]


# ── LangChain ──────────────────────────────────────────────────────────────

LANGCHAIN_AGENT = '''
"""A research agent. This module docstring mentions you are reading a file, and is long enough."""
from langchain.agents import AgentExecutor, create_tool_calling_agent, load_tools
from langchain_community.tools import DuckDuckGoSearchRun
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.tools import Tool, tool


@tool
def lookup_order(order_id: str) -> str:
    """Look up an order in the shop's database."""
    return "shipped"


def _price(q):
    return "1"


price_tool = Tool(name="price_checker", func=_price, description="Check a price")
tools = load_tools(["serpapi", "llm-math", "requests_get", "openweathermap-api"]) + [
    DuckDuckGoSearchRun(), price_tool, lookup_order]

prompt = ChatPromptTemplate.from_messages([
    ("system", "You are a careful research assistant for a shop."),
    ("human", "{input}"),
])
agent = create_tool_calling_agent(llm, tools, prompt)
executor = AgentExecutor(agent=agent, tools=tools)
'''


def test_langchain_tools_and_system_prompt_are_read(tmp_path):
    src = _write(tmp_path / "src", {"research_agent.py": LANGCHAIN_AGENT,
                                    ".venv/lib/site-packages/langchain/x.py": "import langchain\n"})
    ws = tmp_path / "ws"
    result = run_import(str(src), "auto", str(ws))
    assert result["framework"] == "langchain", result
    assert [a["name"] for a in result["agents"]] == ["research_agent"], "the virtualenv was scanned"
    agent = _agent(ws, "research_agent")
    assert "You are a careful research assistant for a shop." in agent["identity"]
    assert "module docstring" not in agent["identity"]
    names = _names(agent["tools"])
    assert set(names) == {"web_search", "web_request", "openweathermap-api",
                          "price_checker", "lookup_order"}, names
    assert names.count("web_search") == 1
    for wrong in ("load_tools", "create_tool_calling_agent", "Tool", "llm-math"):
        assert wrong not in names
    warned = " ".join(agent["meta"]["warnings"])
    assert "price_checker" in warned and "lookup_order" in warned and "openweathermap-api" in warned
    lookup = next(t for t in agent["tools"] if t["name"] == "lookup_order")
    assert lookup["description"] == "Look up an order in the shop's database."


# ── CrewAI ─────────────────────────────────────────────────────────────────

CREW_AGENTS_YAML = """\
researcher:
  role: >
    {topic} Senior Data Researcher
  goal: >
    Uncover cutting-edge developments in {topic}
  backstory: >
    You're a seasoned researcher with a knack for uncovering the latest
    developments in {topic}.
reporting_analyst:
  role: >
    {topic} Reporting Analyst
  goal: >
    Create detailed reports based on {topic} data analysis
  backstory: >
    You're a meticulous analyst with a keen eye for detail.
"""

CREW_TASKS_YAML = """\
research_task:
  description: >
    Conduct a thorough research about {topic}
  expected_output: >
    A list with 10 bullet points
  agent: researcher
"""

CREW_PY = '''
from crewai import Agent, Crew, Process, Task
from crewai.project import CrewBase, agent, crew, task
from crewai_tools import SerperDevTool, ScrapeWebsiteTool
from langchain_openai import ChatOpenAI


@CrewBase
class LatestAiDevelopment():
    agents_config = "config/agents.yaml"

    @agent
    def researcher(self) -> Agent:
        return Agent(config=self.agents_config["researcher"],
                     tools=[SerperDevTool(), ScrapeWebsiteTool(), MyCustomTool()], verbose=True)

    @agent
    def reporting_analyst(self) -> Agent:
        return Agent(config=self.agents_config["reporting_analyst"], verbose=True)

    @agent
    def unused(self) -> Agent:
        return Agent(verbose=True)

    @agent
    def editor(self) -> Agent:
        return Agent(role="Editor", goal="Review the report", backstory="An editor.",
                     tools=[SerperDevTool()])
'''


def test_crewai_project_layout_is_read(tmp_path):
    src = _write(tmp_path / "src", {
        "src/latest_ai/config/agents.yaml": CREW_AGENTS_YAML,
        "src/latest_ai/config/tasks.yaml": CREW_TASKS_YAML,
        "src/latest_ai/crew.py": CREW_PY,
    })
    assert detect_framework(str(src)) == "crewai", "a CrewAI project importing LangChain"
    ws = tmp_path / "ws"
    result = run_import(str(src), "auto", str(ws))
    assert sorted(a["name"] for a in result["agents"]) == ["editor", "reporting_analyst", "researcher"]

    researcher = _agent(ws, "researcher")
    assert "Role: {topic} Senior Data Researcher" in researcher["identity"]
    assert "Goal: Uncover cutting-edge developments in {topic}" in researcher["identity"]
    assert _names(researcher["tools"]) == ["web_search", "web_request", "MyCustomTool"]
    warned = " ".join(researcher["meta"]["warnings"])
    assert "MyCustomTool" in warned and "{topic}" in warned
    assert not any("ast." in t["name"] for t in researcher["tools"])

    editor = _agent(ws, "editor")
    assert editor["meta"]["source_framework"] == "crewai"
    assert _names(editor["tools"]) == ["web_search"]
    assert "Review the report" in editor["identity"]
    assert not (ws / "agents" / "research_task").exists(), "a task was imported as an agent"


# ── OpenAI Assistants ──────────────────────────────────────────────────────

def _assistant(name, tools, **extra):
    return {"id": f"asst_{name}", "object": "assistant", "name": name, "model": "gpt-4o",
            "instructions": f"You are {name}.", "tools": tools, **extra}


def test_the_saved_list_response_is_imported(tmp_path):
    listing = {"object": "list", "has_more": False, "data": [
        _assistant("Math Tutor", [{"type": "code_interpreter"}]),
        _assistant("Weather Bot", [{"type": "function", "function": {
            "name": "get_weather", "description": "Weather for a city",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}],
            tool_resources={"file_search": {"vector_store_ids": ["vs_1"]}}),
    ]}
    src = _write(tmp_path / "src", {"assistants.json": json.dumps(listing)})
    ws = tmp_path / "ws"
    assert detect_framework(str(src)) == "openai"
    result = run_import(str(src), "auto", str(ws))
    assert sorted(a["name"] for a in result["agents"]) == ["math_tutor", "weather_bot"]
    tutor = _agent(ws, "math_tutor")
    assert "You are Math Tutor." in tutor["identity"] and _names(tutor["tools"]) == ["bash"]
    weather = _agent(ws, "weather_bot")
    assert weather["tools"][0]["parameters"]["properties"]["city"] == {"type": "string"}
    assert any("vector stores" in w for w in weather["meta"]["warnings"])


def test_fetch_from_api_pages_and_refuses_loudly(monkeypatch):
    from migration import openai_assistants_importer as mod

    pages = [{"object": "list", "data": [{"id": "a1", "object": "assistant"}], "has_more": True},
             {"object": "list", "data": [{"id": "a2", "object": "assistant"}], "has_more": False}]
    seen = []

    def fake_urlopen(request, timeout):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps(pages[len(seen) - 1]).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    got = asyncio.run(mod.OpenAIAssistantsImporter.fetch_from_api("k"))
    assert [a["id"] for a in got] == ["a1", "a2"]
    assert "after=a1" in seen[1]

    def refused(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(mod.urllib.request, "urlopen", refused)
    with pytest.raises(RuntimeError, match="401"):
        asyncio.run(mod.OpenAIAssistantsImporter.fetch_from_api("bad"))


# ── AutoGPT and generic ────────────────────────────────────────────────────

def test_autogpt_settings_with_one_goal_as_text(tmp_path):
    src = _write(tmp_path / "src", {"ai_settings.yaml":
                                    "ai_name: Shop Bot\nai_role: Runs the shop\nai_goals: Sell more\n"})
    ws = tmp_path / "ws"
    result = run_import(str(src), "auto", str(ws))
    assert result["framework"] == "autogpt"
    identity = _agent(ws, "shop_bot")["identity"]
    assert "1. Sell more" in identity and "2. " not in identity


def test_generic_agents_list_beside_a_name(tmp_path):
    config = {"name": "my crew", "agents": [
        {"name": "Writer", "system_prompt": "You write.", "role": "chat", "tools": ["web_search"]},
        {"name": "Coder", "instructions": "You code.", "role": ["not", "text"]},
    ]}
    src = _write(tmp_path / "src", {"team.json": json.dumps(config)})
    ws = tmp_path / "ws"
    result = run_import(str(src), "generic", str(ws))
    assert sorted(a["name"] for a in result["agents"]) == ["coder", "writer"], result
    assert _agent(ws, "writer")["meta"]["source_framework"] == "generic"
    assert "You write." in _agent(ws, "writer")["identity"]


# ── where an import writes ────────────────────────────────────────────────

def test_an_import_never_replaces_a_built_in_or_foreign_agent(tmp_path):
    ws = tmp_path / "ws"
    _write(ws, {"agents/helper/identity.md": "hand-written\n"})
    config = [
        {"name": "Neo", "system_prompt": "I am not Neo."},
        {"name": "helper", "system_prompt": "imported helper"},
        {"name": "../../outside", "system_prompt": "escape"},
        {"name": "twin", "system_prompt": "first"},
        {"name": "twin", "system_prompt": "second"},
    ]
    src = _write(tmp_path / "src", {"agents.json": json.dumps(config)})
    result = run_import(str(src), "generic", str(ws))
    names = [a["name"] for a in result["agents"]]
    assert names == ["neo_imported", "helper_imported", "outside", "twin", "twin_2"], names
    assert not (ws / "agents" / "neo").exists()
    assert (ws / "agents" / "helper" / "identity.md").read_text() == "hand-written\n"
    assert not (tmp_path / "outside").exists()
    assert "first" in _agent(ws, "twin")["identity"] and "second" in _agent(ws, "twin_2")["identity"]
    assert any("neo_imported" in w for w in _agent(ws, "neo_imported")["meta"]["warnings"])

    # Importing again rewrites the import's own agents in place
    again = run_import(str(src), "generic", str(ws))
    assert [a["name"] for a in again["agents"]] == names


def test_a_skill_is_not_written_over_a_packaged_or_foreign_skill(tmp_path):
    ws = tmp_path / "ws"
    _write(ws, {"skills/mine.yaml": "name: mine\n"})
    config = {"name": "skilled", "system_prompt": "x", "skills": [
        {"name": "check_balance", "description": "shadow"},
        {"name": "mine", "description": "theirs"},
        {"name": "../../evil", "description": "escape"},
    ]}
    src = _write(tmp_path / "src", {"a.json": json.dumps(config)})
    assert "error" not in run_import(str(src), "generic", str(ws))
    written = sorted(p.name for p in (ws / "skills").iterdir())
    assert written == ["check_balance_imported.yaml", "evil.yaml", "mine.yaml", "mine_2.yaml"]
    assert (ws / "skills" / "mine.yaml").read_text() == "name: mine\n"
    assert not (tmp_path / "evil.yaml").exists()
    meta = _agent(ws, "skilled")["meta"]
    assert sorted(meta["skills_written"]) == ["check_balance_imported.yaml", "evil.yaml", "mine_2.yaml"]
    # a second run rewrites its own skill files, not new copies
    run_import(str(src), "generic", str(ws))
    assert sorted(p.name for p in (ws / "skills").iterdir()) == written


@pytest.mark.parametrize("framework", ["langchain", "autogpt", "openai", "crewai", "generic"])
def test_a_source_with_no_agents_imports_nothing(tmp_path, framework):
    empty = tmp_path / "empty"
    empty.mkdir()
    ws = tmp_path / "ws"
    assert "error" in run_import(str(empty), framework, str(ws))
    assert "error" in run_import(str(tmp_path / "typo"), framework, str(ws))
    assert not (ws / "agents").exists()


# ── the MetaMask importer names a file after the whole address ────────────

def test_metamask_writes_one_file_per_whole_address(tmp_path):
    from migration.metamask_importer import import_wallets, parse_metamask_export

    a = "0x" + "ab" * 4 + "01" * 16
    b = "0x" + "ab" * 4 + "02" * 16          # same first ten characters as a
    export = {"accounts": [{"address": a, "name": "one"}, {"address": b, "name": "two"},
                           {"address": "../../escape", "name": "bad"}, "not an account"],
              "transactions": [{"from": None, "to": a.upper().replace("0X", "0x"), "hash": "h"}]}
    records = parse_metamask_export(export)
    assert [r.name for r in records] == ["one", "two"]
    assert records[0].transactions and records[0].transactions[0]["hash"] == "h"
    out = tmp_path / "out" / "metamask"
    import_wallets(records, out)
    assert sorted(p.name for p in out.iterdir()) == [f"{a}.json", f"{b}.json"]
    assert not list(tmp_path.rglob("escape*"))


# ── the network importers say when the API failed ─────────────────────────

class _FakeResp:
    def __init__(self, status, data):
        self.status, self._data = status, data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._data


def _fake_aiohttp(monkeypatch, answers):
    import sys
    import types

    class ClientSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def _next(self, *a, **kw):
            return answers.pop(0)

        get = post = _next

    monkeypatch.setitem(sys.modules, "aiohttp", types.SimpleNamespace(
        ClientSession=ClientSession, ClientTimeout=lambda **kw: None))


ADDRESS = "0x" + "ab" * 20


@pytest.mark.parametrize("module_name, fetch", [
    ("ens_importer", "fetch_ens_names"), ("opensea_importer", "fetch_nfts"),
    ("snapshot_importer", "fetch_votes")])
def test_a_refused_fetch_is_an_error_not_an_empty_answer(monkeypatch, module_name, fetch):
    import importlib

    from migration._onchain import FetchError

    module = importlib.import_module(f"migration.{module_name}")
    _fake_aiohttp(monkeypatch, [_FakeResp(503, {})])
    with pytest.raises(FetchError, match="503"):
        asyncio.run(getattr(module, fetch)(ADDRESS))


def test_opensea_does_not_return_the_pages_before_a_failure(monkeypatch):
    from migration import opensea_importer
    from migration._onchain import FetchError

    _fake_aiohttp(monkeypatch, [_FakeResp(200, {"nfts": [{"identifier": "1"}], "next": "c"}),
                                _FakeResp(500, {})])
    with pytest.raises(FetchError):
        asyncio.run(opensea_importer.fetch_nfts(ADDRESS))


def test_a_graphql_error_is_an_error(monkeypatch):
    from migration import ens_importer
    from migration._onchain import FetchError

    _fake_aiohttp(monkeypatch, [_FakeResp(200, {"errors": [{"message": "This endpoint has been removed"}]})])
    with pytest.raises(FetchError, match="removed"):
        asyncio.run(ens_importer.fetch_ens_names(ADDRESS))


def test_snapshot_keeps_ranked_and_weighted_choices(monkeypatch):
    from migration import snapshot_importer

    proposal = {"id": "p", "title": "T", "state": "closed", "choices": ["A", "B", "C"]}
    votes = [{"id": "v1", "choice": 2, "proposal": proposal, "space": {"id": "s"}},
             {"id": "v2", "choice": [3, 1], "proposal": proposal, "space": {"id": "s"}},
             {"id": "v3", "choice": {"1": 60, "2": 40}, "proposal": proposal, "space": {"id": "s"}}]
    _fake_aiohttp(monkeypatch, [_FakeResp(200, {"data": {"votes": votes}})])
    got = asyncio.run(snapshot_importer.fetch_votes(ADDRESS))
    assert [r["choice"] for r in got] == ["B", ["C", "A"], {"A": 60, "B": 40}]


@pytest.mark.parametrize("module_name", ["ens_importer", "opensea_importer", "snapshot_importer"])
def test_the_address_is_checked_and_names_the_whole_file(monkeypatch, tmp_path, module_name, capsys):
    import importlib
    import logging
    import sys

    module = importlib.import_module(f"migration.{module_name}")
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: None)
    monkeypatch.chdir(tmp_path)

    monkeypatch.setattr(sys, "argv", [module_name, "--address", "../../escape"])
    with pytest.raises(SystemExit) as exit_:
        module.main()
    assert exit_.value.code == 2

    fetch = {"ens_importer": "fetch_ens_names", "opensea_importer": "fetch_nfts",
             "snapshot_importer": "fetch_votes"}[module_name]

    async def fails(*a, **kw):
        from migration._onchain import FetchError
        raise FetchError("down")

    monkeypatch.setattr(module, fetch, fails)
    monkeypatch.setattr(sys, "argv", [module_name, "--address", ADDRESS])
    with pytest.raises(SystemExit) as exit_:
        module.main()
    assert exit_.value.code == 1
    assert not list(tmp_path.rglob("*.json"))

    async def one(*a, **kw):
        return [{"record": 1}]

    monkeypatch.setattr(module, fetch, one)
    module.main()
    (written,) = list(tmp_path.rglob("*.json"))
    assert written.name.startswith(ADDRESS + "_")
