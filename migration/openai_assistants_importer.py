from __future__ import annotations

"""
OpenAI Assistants Importer — converts OpenAI Assistants API configs to The Matrix.

Imports assistant definitions from the JSON files in a directory: one
assistant object, a list of them, or the list response of
``GET /v1/assistants`` as saved (``{"object": "list", "data": [...]}``).
``fetch_from_api`` reads that list from the API for a caller that has a key;
the command line does not call it.
"""

import asyncio
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from migration.base import BaseImporter, ImportedAgent

logger = logging.getLogger(__name__)

# OpenAI tool type -> The Matrix mapping
TOOL_TYPE_MAPPING = {
    "code_interpreter": "bash",
    "retrieval": "file_ops",
    "file_search": "file_ops",
    "function": None,  # handled separately
}


OPENAI_ASSISTANTS_URL = "https://api.openai.com/v1/assistants"


def _assistants_in(data: Any) -> list[dict]:
    """The assistant objects a JSON file holds, in any of the three shapes."""
    if isinstance(data, dict) and data.get("object") == "list":
        data = data.get("data")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and item.get("object") == "assistant"]


class OpenAIAssistantsImporter(BaseImporter):

    @property
    def framework_name(self) -> str:
        return "openai_assistants"

    def detect(self, source_path: str) -> bool:
        path = Path(source_path)
        # Check for exported assistant JSON files
        for json_file in path.glob("*.json"):
            try:
                if _assistants_in(json.loads(json_file.read_text(encoding="utf-8"))):
                    return True
            except Exception:
                continue
        return False

    def import_agents(self, source_path: str) -> list[ImportedAgent]:
        path = Path(source_path)
        agents = []

        for json_file in sorted(path.glob("*.json")):
            try:
                data = json.loads(json_file.read_text(encoding="utf-8"))
                for item in _assistants_in(data):
                    agent = self._convert_assistant(item)
                    if agent:
                        agents.append(agent)
            except Exception as e:
                logger.warning(f"Failed to parse {json_file}: {e}")

        if not agents:
            agents.append(ImportedAgent(
                name="openai_assistant",
                role="conversation",
                system_prompt="Imported OpenAI Assistant. Configure in identity.md.",
                source_framework="openai_assistants",
                warnings=["No assistant JSON found — created default"],
                placeholder=True,
            ))

        return agents

    def _convert_assistant(self, data: dict) -> ImportedAgent | None:
        """Convert an OpenAI Assistant API object to The Matrix format."""
        name = str(data.get("name") or "assistant").lower().replace(" ", "_")
        instructions = data.get("instructions") or ""
        model = data.get("model") or ""
        tools_list = data.get("tools") or []

        # Convert tools
        tools = []
        warnings = []
        for tool in tools_list:
            if not isinstance(tool, dict):
                continue
            tool_type = tool.get("type", "")
            mapped = TOOL_TYPE_MAPPING.get(tool_type)
            if mapped:
                tools.append({"name": mapped, "source": f"openai_{tool_type}"})
            elif tool_type == "function":
                fn = tool.get("function", {})
                fn_name = fn.get("name", "custom_function")
                tools.append({
                    "name": fn_name,
                    "description": fn.get("description", ""),
                    "parameters": fn.get("parameters", {}),
                    "source": "openai_function",
                })
                warnings.append(f"Function tool '{fn_name}' needs a handler implementation in The Matrix")
            elif tool_type:
                warnings.append(f"Tool type '{tool_type}' has no The Matrix equivalent and was not imported")

        # Files and vector stores stay with OpenAI
        resources = data.get("tool_resources") or {}
        if isinstance(resources, dict):
            for kind, held in resources.items():
                if isinstance(held, dict) and any(held.get(k) for k in ("file_ids", "vector_store_ids")):
                    warnings.append(
                        f"The assistant's {kind} files and vector stores are not imported; "
                        f"copy the files into the workspace yourself")

        # Determine role
        has_execution_tools = any(t["name"] in ("bash", "file_ops") for t in tools)
        role = "execution" if has_execution_tools else "conversation"

        return ImportedAgent(
            name=name,
            role=role,
            system_prompt=instructions or f"Imported from OpenAI Assistants (model: {model})",
            tools=tools,
            source_framework="openai_assistants",
            source_config={"model": model, "id": data.get("id", "")},
            warnings=warnings,
        )

    @staticmethod
    async def fetch_from_api(api_key: str, *, url: str = OPENAI_ASSISTANTS_URL,
                             timeout: float = 30.0) -> list[dict]:
        """Every assistant the key's project holds, read from the OpenAI API
        page by page (``limit=100``, then ``after`` the last id while
        ``has_more``).

        Raises RuntimeError when the API refuses or cannot be reached. It used
        to log the failure and return ``[]``, the same answer as a project with
        no assistants, so a wrong key or a network failure read as "nothing
        to import". Write the result to a JSON file in a directory and import
        that directory to convert them.
        """
        def get(after: str | None) -> dict:
            query = {"limit": "100", "order": "asc"}
            if after:
                query["after"] = after
            request = urllib.request.Request(
                f"{url}?{urllib.parse.urlencode(query)}",
                headers={"Authorization": f"Bearer {api_key}", "OpenAI-Beta": "assistants=v2"},
            )
            try:
                with urllib.request.urlopen(request, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raise RuntimeError(f"OpenAI API answered HTTP {e.code} listing assistants") from e
            except (urllib.error.URLError, OSError, ValueError) as e:
                raise RuntimeError(f"Could not list assistants from the OpenAI API: {e}") from e

        assistants: list[dict] = []
        after = None
        while True:
            page = await asyncio.to_thread(get, after)
            items = page.get("data") if isinstance(page, dict) else None
            if not isinstance(items, list):
                raise RuntimeError("OpenAI API answered without a list of assistants")
            assistants.extend(i for i in items if isinstance(i, dict))
            if not page.get("has_more") or not items:
                return assistants
            after = items[-1].get("id")
            if not after:
                return assistants
