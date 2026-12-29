from __future__ import annotations

"""
LangChain Importer — converts LangChain agents to The Matrix format.

Reads a LangChain project's Python source (it is parsed, never run) and
writes one agent per file that defines a prompt or tools:

* the system prompt: a ``("system", "...")`` message, ``SystemMessage(...)``,
  a ``system_message=``/``system_prompt=``/``prefix=``/``instructions=``
  keyword, or else the longest string that reads like one ("you are ...");
* the tools: the names given to ``load_tools([...])``, LangChain's tool
  classes (``DuckDuckGoSearchRun()``, ``PythonREPLTool()`` ...), and the
  project's own tools (``Tool(name=...)``, ``StructuredTool.from_function``,
  functions decorated with ``@tool``). A tool with a Matrix equivalent is
  mapped to it (``web_search``, ``bash``, ``web_request``, ``file_ops``);
  any other is kept with its description and a warning that it needs a
  handler, and ``llm-math``/``human`` are dropped.
"""

import ast
import json
import logging
from pathlib import Path

from migration.base import BaseImporter, ImportedAgent, iter_project_files

logger = logging.getLogger(__name__)

# load_tools() names -> The Matrix tool (None: no tool needed)
TOOL_MAPPING = {
    "serpapi": "web_search",
    "google-search": "web_search",
    "google-serper": "web_search",
    "ddg-search": "web_search",
    "searx-search": "web_search",
    "wikipedia": "web_search",
    "arxiv": "web_search",
    "python_repl": "bash",
    "terminal": "bash",
    "shell": "bash",
    "requests": "web_request",
    "requests_all": "web_request",
    "requests_get": "web_request",
    "requests_post": "web_request",
    "human": None,
    "llm-math": None,
}

# LangChain tool classes (lowercased) -> The Matrix tool
CLASS_MAPPING = {
    "duckduckgosearchrun": "web_search",
    "duckduckgosearchresults": "web_search",
    "tavilysearchresults": "web_search",
    "tavilysearch": "web_search",
    "googlesearchrun": "web_search",
    "googlesearchresults": "web_search",
    "googleserperrun": "web_search",
    "bravesearch": "web_search",
    "wikipediaqueryrun": "web_search",
    "arxivqueryrun": "web_search",
    "pythonrepltool": "bash",
    "pythonastrepltool": "bash",
    "shelltool": "bash",
    "requestsgettool": "web_request",
    "requestsposttool": "web_request",
    "readfiletool": "file_ops",
    "writefiletool": "file_ops",
    "listdirectorytool": "file_ops",
}

# Keywords whose string value is the agent's system prompt
PROMPT_KEYWORDS = ("system_message", "system_prompt", "prefix", "instructions")

_PROMPT_HINTS = ("you are", "assistant", "your role", "your job", "your task")


def _const_str(node) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _kw(node: ast.Call, name: str):
    for kw in node.keywords:
        if kw.arg == name:
            return kw.value
    return None


class LangChainImporter(BaseImporter):

    @property
    def framework_name(self) -> str:
        return "langchain"

    def detect(self, source_path: str) -> bool:
        """Detect if this is a LangChain project."""
        path = Path(source_path)
        if not path.exists():
            return False

        # Check for LangChain imports in Python files
        for py_file in iter_project_files(path, "*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                if "langchain" in content:
                    return True
            except Exception:
                continue

        # Check requirements
        req_file = path / "requirements.txt"
        if req_file.exists() and "langchain" in req_file.read_text(errors="ignore"):
            return True

        return False

    def import_agents(self, source_path: str) -> list[ImportedAgent]:
        """Import LangChain agents from Python source files."""
        path = Path(source_path)
        agents = []

        for py_file in iter_project_files(path, "*.py"):
            try:
                content = py_file.read_text(encoding="utf-8", errors="ignore")
                if "langchain" not in content:
                    continue

                extracted = self._extract_agent_config(content, py_file.name)
                if extracted:
                    extracted.source_config["source_file"] = py_file.relative_to(path).as_posix()
                    agents.append(extracted)
            except Exception as e:
                logger.warning(f"Failed to parse {py_file}: {e}")

        if not agents:
            # Create a default agent from the project
            agents.append(ImportedAgent(
                name="langchain_agent",
                role="execution",
                system_prompt="Imported LangChain agent. Configure system prompt in identity.md.",
                source_framework="langchain",
                warnings=["No agent definition found — created default agent"],
                placeholder=True,
            ))

        return agents

    def _extract_agent_config(self, source: str, filename: str) -> ImportedAgent | None:
        """Extract agent configuration from LangChain Python source."""
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return None

        explicit_prompts: list[str] = []
        loose_prompt = ""
        docstrings = {
            id(node.body[0].value)
            for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.body and isinstance(node.body[0], ast.Expr)
            and _const_str(node.body[0].value) is not None
        }
        tools: list[dict] = []
        warnings: list[str] = []
        agent_name = filename[:-3] if filename.endswith(".py") else filename

        def add_tool(tool: dict, unmapped: str = "") -> None:
            if any(t["name"] == tool["name"] for t in tools):
                return
            tools.append(tool)
            if unmapped:
                warnings.append(
                    f"Tool '{unmapped}' has no direct The Matrix mapping — "
                    f"it needs a handler (a skill) before an agent can call it")

        for node in ast.walk(tree):
            # @tool-decorated functions: the project's own tools
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for dec in node.decorator_list:
                    target = dec.func if isinstance(dec, ast.Call) else dec
                    dec_name = target.id if isinstance(target, ast.Name) else (
                        target.attr if isinstance(target, ast.Attribute) else "")
                    if dec_name != "tool":
                        continue
                    name = node.name
                    if isinstance(dec, ast.Call) and dec.args and _const_str(dec.args[0]):
                        name = _const_str(dec.args[0])
                    add_tool({"name": name, "description": ast.get_docstring(node) or "",
                              "source": "langchain_tool"}, unmapped=name)

            if isinstance(node, ast.Call):
                func_name = _call_name(node)
                func_lower = func_name.lower()

                if func_name == "load_tools" and node.args and isinstance(node.args[0], (ast.List, ast.Tuple)):
                    for elt in node.args[0].elts:
                        tool_name = _const_str(elt)
                        if tool_name is None:
                            continue
                        if tool_name in TOOL_MAPPING:
                            mapped = TOOL_MAPPING[tool_name]
                            if mapped:
                                add_tool({"name": mapped, "source": tool_name})
                        else:
                            add_tool({"name": tool_name, "source": "langchain_load_tools"},
                                     unmapped=tool_name)

                elif func_lower in CLASS_MAPPING:
                    add_tool({"name": CLASS_MAPPING[func_lower], "source": func_name})

                elif func_name == "Tool" or (
                        func_name in ("from_function", "from_tool")
                        and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name)
                        and node.func.value.id in ("Tool", "StructuredTool")):
                    name = _const_str(_kw(node, "name"))
                    if name is None and func_name == "Tool" and node.args:
                        name = _const_str(node.args[0])
                    if name is None:
                        func = _kw(node, "func")
                        if isinstance(func, ast.Name):
                            name = func.id
                    if name:
                        add_tool({"name": name,
                                  "description": _const_str(_kw(node, "description")) or "",
                                  "source": "langchain_tool"}, unmapped=name)

                # Explicit system prompts
                if func_name == "SystemMessage":
                    text = _const_str(_kw(node, "content")) or (
                        _const_str(node.args[0]) if node.args else None)
                    if text:
                        explicit_prompts.append(text)
                elif func_name in ("from_messages", "ChatPromptTemplate") and node.args:
                    messages = node.args[0]
                    if isinstance(messages, (ast.List, ast.Tuple)):
                        for msg in messages.elts:
                            if (isinstance(msg, ast.Tuple) and len(msg.elts) == 2
                                    and _const_str(msg.elts[0]) == "system"
                                    and _const_str(msg.elts[1])):
                                explicit_prompts.append(_const_str(msg.elts[1]))
                for kw in node.keywords:
                    if kw.arg in PROMPT_KEYWORDS and _const_str(kw.value):
                        explicit_prompts.append(_const_str(kw.value))

            # A string that reads like a system prompt (docstrings excluded)
            if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                    and id(node) not in docstrings):
                val = node.value
                if len(val) > 50 and any(kw in val.lower() for kw in _PROMPT_HINTS):
                    if len(val) > len(loose_prompt):
                        loose_prompt = val

            # agent_name = "..." names the agent
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if (isinstance(target, ast.Name) and target.id.lower() == "agent_name"
                            and _const_str(node.value)):
                        agent_name = _const_str(node.value)

        system_prompt = explicit_prompts[0] if explicit_prompts else loose_prompt
        if not system_prompt and not tools:
            return None

        # Determine role based on tools
        role = "conversation"
        if any(t["name"] in ("bash", "web_request", "file_ops") for t in tools):
            role = "execution"

        return ImportedAgent(
            name=agent_name,
            role=role,
            system_prompt=system_prompt or f"Imported from LangChain ({filename})",
            tools=tools,
            source_framework="langchain",
            source_config={"source_file": filename},
            warnings=warnings,
        )
