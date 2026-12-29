"""
Base Importer — abstract base class for all framework importers.

Each importer converts a source framework's agent definition into
The Matrix's agent format: identity.md, tools, skills, and config.

Where an imported agent is written (``write_agent``):

* Its name becomes a directory under ``<workspace>/agents/`` and the gateway
  reads ``agents/<name>/identity.md`` as that agent's prompt (runtime/
  react_loop.py), a workspace prompt replacing the packaged one of the same
  name (runtime/shipped.py). So a name is reduced to lowercase letters,
  digits, ``_`` and ``-`` (``safe_name``), and an imported agent never takes
  the name of a packaged agent (Trinity, Neo, Morpheus) or of an agent
  directory the importer did not write (one without ``import_meta.json``):
  it is written as ``<name>_imported`` with a warning. Before this, a CrewAI
  agent whose role was "Neo", or a name such as ``../../x``, replaced Neo's
  prompt or wrote outside the workspace.
* Two agents of one run with the same name are written as ``<name>``,
  ``<name>_2`` ...; the second used to overwrite the first.
* A skill is written to ``<workspace>/skills/<name>.yaml`` under the same
  rules: not over a packaged skill's name, and not over a skill file the
  importer did not write (the ones it wrote are listed in each agent's
  ``import_meta.json`` under ``skills_written``).
"""

import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: The agents the platform ships. A workspace prompt of the same name replaces
#: the packaged one, so an import never takes these names.
CORE_AGENTS = frozenset({"neo", "trinity", "morpheus"})

#: The folder that holds the packages (a clone's root, or site-packages).
_PACKAGE_PARENT = Path(__file__).resolve().parent.parent


def safe_name(name: Any, fallback: str = "imported_agent") -> str:
    """*name* as a single, safe directory or file name: lowercase, every run
    of characters other than letters, digits, ``_`` and ``-`` replaced by one
    ``_``, trimmed of ``_``/``-`` and cut to 64 characters; *fallback* when
    nothing is left. ``"Senior Researcher"`` -> ``senior_researcher``,
    ``"../../etc"`` -> ``etc``."""
    text = "" if name is None else str(name)
    text = re.sub(r"[^a-z0-9_-]+", "_", text.strip().lower())
    text = text.strip("_-")[:64].strip("_-")
    return text or fallback


def _plain(name: Any) -> str:
    """*name* lowercased with its spaces as ``_``: a change ``safe_name`` makes
    that needs no warning."""
    return re.sub(r"\s+", "_", str(name).strip().lower())


def _reserved_skill_names() -> set[str]:
    """The stems of the skills the platform ships (skills/*.py, *.yaml)."""
    folder = _PACKAGE_PARENT / "skills"
    if not folder.is_dir():
        return set()
    return {p.stem.lower() for p in folder.iterdir()
            if p.suffix in (".py", ".yaml", ".yml") and not p.name.startswith("_")}


@dataclass
class ImportedAgent:
    """Result of importing an agent from another framework."""
    name: str
    role: str  # "execution", "conversation", or "guidance"
    system_prompt: str
    tools: list[dict] = field(default_factory=list)
    skills: list[dict] = field(default_factory=list)
    config: dict = field(default_factory=dict)
    source_framework: str = ""
    source_config: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    # True for the stand-in an importer returns when it found no agent
    # definition at all: run_import writes none of these (see migrate.py).
    placeholder: bool = False


#: Directories a project scan skips: installed packages and tool caches hold
#: other projects' code (a virtualenv's site-packages holds LangChain's own
#: source), which is neither the project's agents nor quick to read.
SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".env", "node_modules",
    "site-packages", "dist-packages", "__pycache__", ".tox", ".nox",
    ".mypy_cache", ".pytest_cache", "build", "dist",
})


def iter_project_files(root: Path, pattern: str):
    """The files under *root* matching *pattern*, sorted, outside SKIP_DIRS."""
    root = Path(root)
    if not root.exists():
        return
    for path in sorted(root.rglob(pattern)):
        rel = path.relative_to(root).parts[:-1]
        if any(part in SKIP_DIRS for part in rel):
            continue
        if path.is_file():
            yield path


class BaseImporter(ABC):
    """Abstract base class for framework importers."""

    def __init__(self, workspace: str = "."):
        self.workspace = Path(workspace)
        self._written_agents: set[str] = set()
        self._written_skills: set[str] = set()

    @property
    @abstractmethod
    def framework_name(self) -> str:
        ...

    @abstractmethod
    def detect(self, source_path: str) -> bool:
        """Detect if the source path contains a project from this framework."""
        ...

    @abstractmethod
    def import_agents(self, source_path: str) -> list[ImportedAgent]:
        """Import all agents from the source project."""
        ...

    # ─── Where an import may write (see the module docstring) ─────────────

    def _agent_dir_is_ours(self, name: str) -> bool:
        agent_dir = self.workspace / "agents" / name
        return not agent_dir.exists() or (agent_dir / "import_meta.json").is_file()

    def _place_agent(self, agent: ImportedAgent) -> str:
        """The directory name *agent* is written under; sets ``agent.name`` to
        it and adds a warning when it differs from the name imported."""
        wanted = agent.name
        base = safe_name(wanted, fallback=safe_name(agent.source_framework, "imported") + "_agent")
        if base in CORE_AGENTS or base in self._shipped_agents() or not self._agent_dir_is_ours(base):
            base = f"{base}_imported"
        name, n = base, 1
        while name in self._written_agents or not self._agent_dir_is_ours(name):
            n += 1
            name = f"{base}_{n}"
        if name != _plain(wanted):
            agent.warnings.append(
                f"Written as '{name}': the name '{wanted}' is not a safe directory name, "
                f"names a built-in agent or an agent not written by an import, "
                f"or was already used in this import"
            )
        self._written_agents.add(name)
        agent.name = name
        return name

    @staticmethod
    def _shipped_agents() -> set[str]:
        folder = _PACKAGE_PARENT / "agents"
        if not folder.is_dir():
            return set()
        return {p.name for p in folder.iterdir() if p.is_dir()}

    def _imported_skill_files(self) -> set[str]:
        """The skill files an import wrote, as its agents' import_meta.json list them."""
        owned: set[str] = set(self._written_skills)
        agents_dir = self.workspace / "agents"
        if agents_dir.is_dir():
            for meta in agents_dir.glob("*/import_meta.json"):
                try:
                    owned.update(json.loads(meta.read_text(encoding="utf-8")).get("skills_written", []))
                except (OSError, ValueError, AttributeError):
                    continue
        return owned

    def _place_skill(self, skill: dict, agent: ImportedAgent, owned: set[str]) -> str:
        wanted = skill.get("name", "imported_skill")
        base = safe_name(wanted, fallback="imported_skill")
        if base in _reserved_skill_names():
            base = f"{base}_imported"
        name, n = base, 1
        while True:
            filename = f"{name}.yaml"
            path = self.workspace / "skills" / filename
            taken_now = filename in self._written_skills
            foreign = path.exists() and filename not in owned
            if not taken_now and not foreign:
                break
            n += 1
            name = f"{base}_{n}"
        if name != _plain(wanted):
            agent.warnings.append(
                f"Skill '{wanted}' written as '{name}': not a safe file name, the name of a "
                f"packaged skill or a skill file not written by an import, or already used"
            )
        self._written_skills.add(f"{name}.yaml")
        return name

    def write_agent(self, agent: ImportedAgent) -> Path:
        """Write an imported agent to the Matrix agents directory.

        The name it is written under can differ from ``agent.name`` as
        imported (see the module docstring); ``agent.name`` is set to it and
        a warning says why."""
        self._place_agent(agent)
        agent_dir = self.workspace / "agents" / agent.name
        agent_dir.mkdir(parents=True, exist_ok=True)

        # Write identity.md
        identity = f"""# {agent.name}

## Role
{agent.role}

## System Prompt
{agent.system_prompt}

## Source
Imported from {agent.source_framework}
"""
        (agent_dir / "identity.md").write_text(identity, encoding="utf-8")

        # Write tools config
        if agent.tools:
            (agent_dir / "tools.json").write_text(
                json.dumps(agent.tools, indent=2, default=str), encoding="utf-8"
            )

        # Write skills
        skills_written = []
        owned = self._imported_skill_files() if agent.skills else set()
        for skill in agent.skills:
            skill_name = self._place_skill(skill, agent, owned)
            skill = {**skill, "name": skill_name}
            skill_path = self.workspace / "skills" / f"{skill_name}.yaml"
            skill_path.parent.mkdir(parents=True, exist_ok=True)
            import yaml
            skill_path.write_text(yaml.safe_dump(skill, default_flow_style=False), encoding="utf-8")
            skills_written.append(skill_path.name)

        # Write import metadata. A source value JSON cannot hold (a YAML date,
        # say) is written as its text rather than failing the import.
        meta = {
            "source_framework": agent.source_framework,
            "source_config": agent.source_config,
            "skills_written": skills_written,
            "warnings": agent.warnings,
        }
        (agent_dir / "import_meta.json").write_text(
            json.dumps(meta, indent=2, default=str), encoding="utf-8"
        )

        logger.info(f"Wrote imported agent '{agent.name}' to {agent_dir}")
        return agent_dir

    def import_and_write(self, source_path: str) -> list[Path]:
        """Import agents from source and write them to the workspace."""
        agents = self.import_agents(source_path)
        paths = []
        for agent in agents:
            path = self.write_agent(agent)
            paths.append(path)
        return paths
