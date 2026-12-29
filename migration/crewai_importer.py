from __future__ import annotations

"""
CrewAI Importer — converts CrewAI crew and agent definitions to The Matrix.

Parses CrewAI's YAML agent configs and its Python source (parsed, never
run), and converts each agent it finds to The Matrix's agent format (see
base.py). Tasks and the crew's process are not carried over.

Two YAML layouts are read: CrewAI's own project layout, ``config/agents.yaml``
mapping each agent's name to its ``role``, ``goal`` and ``backstory`` (what
``crewai create crew`` writes), and a file with an ``agents:`` list or
mapping. In Python, ``Agent(role=..., goal=..., backstory=..., tools=[...])``
is read, and ``Agent(config=self.agents_config["name"], tools=[...])`` (the
``@agent`` methods of a ``@CrewBase`` class) adds its tools to the YAML agent
it names. Tools from ``crewai_tools`` with a Matrix equivalent are mapped to
it; any other is kept with a warning that it needs a handler.
"""

import ast
import json
import logging
from pathlib import Path

from migration.base import BaseImporter, ImportedAgent, iter_project_files

logger = logging.getLogger(__name__)


# crewai_tools classes (lowercased) -> The Matrix tool
TOOL_MAPPING = {
    "serperdevtool": "web_search",
    "websitesearchtool": "web_search",
    "exasearchtool": "web_search",
    "bravesearchtool": "web_search",
    "tavilysearchtool": "web_search",
    "scrapewebsitetool": "web_request",
    "seleniumscrapingtool": "web_request",
    "firecrawlscrapewebsitetool": "web_request",
    "fileread_tool": "file_ops",
    "filereadtool": "file_ops",
    "filewritertool": "file_ops",
    "directoryreadtool": "file_ops",
    "directorysearchtool": "file_ops",
    "codeinterpretertool": "bash",
}

_AGENT_KEYS = ("role", "goal", "backstory")


def _is_crew_agent(cfg) -> bool:
    """A CrewAI agent config: CrewAI requires a role with a goal and a
    backstory, which tells it from another framework's agents list (whose
    ``role`` is often all it shares)."""
    return isinstance(cfg, dict) and "role" in cfg and ("goal" in cfg or "backstory" in cfg)


def _text(value) -> str:
    return "" if value is None else str(value).strip()


def _classify(role_desc: str, goal: str) -> str:
    role_lower = f"{role_desc} {goal}".lower()
    if any(kw in role_lower for kw in ["execute", "code", "develop", "build", "deploy"]):
        return "execution"
    if any(kw in role_lower for kw in ["guide", "mentor", "review", "security", "risk"]):
        return "guidance"
    return "conversation"


def _tool_entry(name: str) -> tuple[dict, str]:
    """(the tool entry, a warning or "") for a CrewAI tool name."""
    mapped = TOOL_MAPPING.get(name.lower())
    if mapped:
        return {"name": mapped, "source": name}, ""
    return ({"name": name, "source": "crewai"},
            f"Tool '{name}' has no direct The Matrix mapping — it needs a handler "
            f"(a skill) before an agent can call it")


def _add_tools(agent: ImportedAgent, names) -> None:
    for name in names:
        entry, warning = _tool_entry(str(name))
        if any(t["name"] == entry["name"] for t in agent.tools):
            continue
        agent.tools.append(entry)
        if warning:
            agent.warnings.append(warning)


def _ast_tool_names(node) -> list[str]:
    """The tool names in a ``tools=[...]`` list: ``SerperDevTool()`` and
    ``search_tool`` both name a tool (the class, or the variable)."""
    names = []
    if isinstance(node, (ast.List, ast.Tuple)):
        for elt in node.elts:
            if isinstance(elt, ast.Call):
                func = elt.func
                names.append(func.id if isinstance(func, ast.Name) else getattr(func, "attr", ""))
            elif isinstance(elt, ast.Name):
                names.append(elt.id)
            elif isinstance(elt, ast.Attribute):
                names.append(elt.attr)
            elif isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                names.append(elt.value)
    return [n for n in names if n]


class CrewAIImporter(BaseImporter):

    @property
    def framework_name(self) -> str:
        return "crewai"

    def detect(self, source_path: str) -> bool:
        path = Path(source_path)
        for py_file in iter_project_files(path, "*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                if "crewai" in content:
                    return True
            except Exception:
                continue

        # A CrewAI YAML agent config, in either layout
        return bool(self._parse_yaml_configs(path))

    def import_agents(self, source_path: str) -> list[ImportedAgent]:
        path = Path(source_path)

        # YAML configs first (CrewAI's project layout)
        agents = self._parse_yaml_configs(path)
        by_name = {a.name: a for a in agents}

        # Python source: Agent(...) calls
        for py_file in iter_project_files(path, "*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                if "crewai" not in content:
                    continue
                extracted, config_tools = self._extract_from_python(content, py_file.name)
                for key, tool_names in config_tools.items():
                    target = by_name.get(key)
                    if target is not None:
                        _add_tools(target, tool_names)
                    else:
                        logger.warning("%s: Agent(config=...[%r]) names no agent in the YAML config",
                                       py_file, key)
                for agent in extracted:
                    if agent.name not in by_name:
                        by_name[agent.name] = agent
                        agents.append(agent)
            except Exception as e:
                logger.warning(f"Failed to parse {py_file}: {e}")

        if not agents:
            agents.append(ImportedAgent(
                name="crewai_agent",
                role="execution",
                system_prompt="Imported CrewAI agent. Configure in identity.md.",
                source_framework="crewai",
                warnings=["No CrewAI agent definitions found — created default"],
                placeholder=True,
            ))

        return agents

    def _parse_yaml_configs(self, path: Path) -> list[ImportedAgent]:
        """Parse CrewAI YAML agent configurations."""
        agents: list[ImportedAgent] = []
        try:
            import yaml
        except ImportError:
            return agents

        files = [*iter_project_files(path, "*.yaml"), *iter_project_files(path, "*.yml")]
        for yaml_file in files:
            try:
                data = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    continue

                if "agents" in data:
                    agent_configs = data["agents"]
                else:
                    # CrewAI's layout: the file is a mapping of name -> agent
                    agent_configs = {
                        k: v for k, v in data.items()
                        if _is_crew_agent(v)
                    }

                if isinstance(agent_configs, list):
                    for cfg in agent_configs:
                        agent = self._convert_yaml_agent(cfg)
                        if agent:
                            agents.append(agent)
                elif isinstance(agent_configs, dict):
                    for name, cfg in agent_configs.items():
                        if isinstance(cfg, dict):
                            cfg = {**cfg, "name": cfg.get("name", name)}
                            agent = self._convert_yaml_agent(cfg)
                            if agent:
                                agents.append(agent)
            except Exception as e:
                logger.debug(f"YAML parse skip {yaml_file}: {e}")

        return agents

    def _convert_yaml_agent(self, cfg: dict) -> ImportedAgent | None:
        """Convert a CrewAI YAML agent config to ImportedAgent."""
        if not _is_crew_agent(cfg):
            return None

        role_desc = _text(cfg.get("role"))
        goal = _text(cfg.get("goal"))
        backstory = _text(cfg.get("backstory"))
        name = _text(cfg.get("name")) or role_desc or "crew_agent"
        name = name.lower().replace(" ", "_")

        prompt_parts = []
        if role_desc:
            prompt_parts.append(f"Role: {role_desc}")
        if goal:
            prompt_parts.append(f"Goal: {goal}")
        if backstory:
            prompt_parts.append(f"Backstory: {backstory}")
        system_prompt = "\n".join(prompt_parts) or f"CrewAI agent: {name}"

        agent = ImportedAgent(
            name=name,
            role=_classify(role_desc, goal),
            system_prompt=system_prompt,
            source_framework="crewai",
            source_config=cfg,
        )
        tools = cfg.get("tools", [])
        if isinstance(tools, list):
            _add_tools(agent, [t for t in tools if isinstance(t, str)])
        if "{" in system_prompt and "}" in system_prompt:
            agent.warnings.append(
                "The prompt holds CrewAI input placeholders such as {topic}; "
                "replace them with text in identity.md")
        return agent

    def _extract_from_python(self, source: str, filename: str
                             ) -> tuple[list[ImportedAgent], dict[str, list[str]]]:
        """The agents ``Agent(role=..., ...)`` calls define, and the tools of
        each ``Agent(config=self.agents_config["name"], tools=[...])`` by name."""
        agents: list[ImportedAgent] = []
        config_tools: dict[str, list[str]] = {}
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return agents, config_tools

        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue

            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr

            if func_name != "Agent":
                continue

            kwargs = {kw.arg: kw.value for kw in node.keywords if kw.arg}
            tool_names = _ast_tool_names(kwargs.get("tools"))

            config = kwargs.get("config")
            if isinstance(config, ast.Subscript):
                key = config.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    config_tools.setdefault(key.value, []).extend(tool_names)
                    continue

            fields = {
                key: kwargs[key].value
                for key in (*_AGENT_KEYS, "name")
                if isinstance(kwargs.get(key), ast.Constant) and isinstance(kwargs[key].value, str)
            }
            if not any(key in fields for key in _AGENT_KEYS):
                continue

            role_desc = fields.get("role", "")
            goal = fields.get("goal", "")
            name = (fields.get("name") or role_desc or f"crew_{len(agents) + 1}").lower().replace(" ", "_")

            prompt_parts = []
            if role_desc:
                prompt_parts.append(f"Role: {role_desc.strip()}")
            if goal:
                prompt_parts.append(f"Goal: {goal.strip()}")
            if "backstory" in fields:
                prompt_parts.append(f"Backstory: {fields['backstory'].strip()}")

            agent = ImportedAgent(
                name=name,
                role=_classify(role_desc, goal),
                system_prompt="\n".join(prompt_parts) or f"CrewAI agent from {filename}",
                source_framework="crewai",
                source_config={**fields, "source_file": filename},
            )
            _add_tools(agent, tool_names)
            agents.append(agent)

        return agents, config_tools
