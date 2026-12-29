"""
Component Exporter — receives and unpacks component bundles from Matrix.

The Matrix private runtime packages components via its own exporter
(strips private refs, security layers, and internal routing), then
sends the sanitized bundle here for deployment into the public runtime.

This module:
    - Validates the incoming bundle structure: the component name, the
      version, and every file name, which must be a relative path that stays
      inside the component's directory (see ``safe_relative_path``)
    - Extracts component metadata and source files
    - Refuses a bundle in which a private reference slipped through
    - Prepares the component package for the sanitizer stage

A private reference is refused, not stripped. The exporter used to replace
only the text that matched (``PRIVATE_KEY =``) with a comment, which left the
value after it in the file, and removed markers such as ``DO_NOT_EXPORT`` so
the sanitizer, the stage that blocks a component, never saw them: a file its
author marked "do not export" went on to deployment with the marker gone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from pathlib import PurePosixPath
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ExportBundle:
    """Validated component bundle ready for sanitization."""
    component_name: str
    version: str
    source_files: dict[str, str]       # filename -> content
    metadata: dict[str, Any]
    content_hash: str
    exported_at: float = field(default_factory=time.time)

    @property
    def file_count(self) -> int:
        return len(self.source_files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "component_name": self.component_name,
            "version": self.version,
            "file_count": self.file_count,
            "content_hash": self.content_hash,
            "exported_at": self.exported_at,
            "metadata": self.metadata,
        }


#: A component's name: also the name of the directory it is staged and
#: deployed under, so it can name no other directory.
COMPONENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

#: A version: one path segment (it names the staging directory), starting
#: with a letter or digit, so it can be neither "." nor "..".
VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$")

#: The deployer writes this file beside a component's own files.
RESERVED_FILENAMES = frozenset({"_deployment.json"})


def safe_relative_path(filename: Any) -> PurePosixPath:
    """*filename* as a relative path that stays inside the directory it is
    written under, or ValueError.

    A bundle's file names become paths under the staging directory here and
    under the runtime directory in the deployer, so a name such as
    ``../../gateway/server.py`` or ``/etc/cron.d/x`` would write outside both.
    Sub-directories (``lib/util.py``) are allowed; an absolute path, a
    backslash, an empty, ``.`` or ``..`` segment, a NUL, and the deployer's own
    ``_deployment.json`` at the top level are not.
    """
    if not isinstance(filename, str) or not filename:
        raise ValueError(f"Invalid file name {filename!r}: must be a non-empty string")
    if "\\" in filename or "\x00" in filename:
        raise ValueError(f"Invalid file name {filename!r}: backslash or NUL")
    if filename.startswith("/"):
        raise ValueError(f"Invalid file name {filename!r}: must be a relative path")
    parts = filename.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(
            f"Invalid file name {filename!r}: empty, '.' or '..' path segment")
    if filename in RESERVED_FILENAMES:
        raise ValueError(f"Invalid file name {filename!r}: reserved by the deployer")
    return PurePosixPath(*parts)


# Patterns that should NEVER appear in exported components
_PRIVATE_PATTERNS = [
    re.compile(r"PRIVATE_KEY\s*=", re.IGNORECASE),
    re.compile(r"SEED_PHRASE\s*=", re.IGNORECASE),
    re.compile(r"WALLET_SECRET\s*=", re.IGNORECASE),
    re.compile(r"DARDAN_CONFIG", re.IGNORECASE),
    re.compile(r"INTERNAL_USE_ONLY", re.IGNORECASE),
    re.compile(r"DO_NOT_EXPORT", re.IGNORECASE),
    re.compile(r"CLOSED_SOURCE_ONLY", re.IGNORECASE),
    re.compile(r"MatrixSecurityLayer", re.IGNORECASE),
    re.compile(r"NeoSafe\.internal", re.IGNORECASE),
    re.compile(r"matrix\.private\.", re.IGNORECASE),
]


class ComponentExporter:
    """Receives, validates, and unpacks component bundles from Matrix.

    Usage::

        exporter = ComponentExporter(staging_dir="data/bridge/staging")
        bundle = await exporter.receive_bundle(raw_bundle_dict)
        # bundle is now an ExportBundle ready for sanitization
    """

    def __init__(self, staging_dir: str = "data/bridge/staging"):
        self.staging_dir = Path(staging_dir)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

    async def receive_bundle(self, raw: dict[str, Any]) -> ExportBundle:
        """Validate and unpack a raw component bundle.

        Args:
            raw: Dictionary with keys: component_name, version, files, metadata

        Returns:
            ExportBundle ready for the sanitizer.

        Raises:
            ValueError: If the bundle is malformed or contains private data.
                Nothing is staged then.
        """
        self._validate_structure(raw)

        component_name = raw["component_name"]
        version = raw.get("version", "1.0.0")
        files = dict(raw["files"])  # dict of filename -> content
        metadata = raw.get("metadata", {})

        # Refuse a bundle with a residual private reference (see the module
        # docstring for why it is no longer stripped).
        self._refuse_private_refs(files)

        # Compute deterministic content hash
        content_hash = self._compute_hash(files)

        bundle = ExportBundle(
            component_name=component_name,
            version=version,
            source_files=files,
            metadata=metadata,
            content_hash=content_hash,
        )

        # Stage the bundle to disk
        await self._stage_bundle(bundle)

        logger.info(
            "Received bundle: %s v%s (%d files, hash=%s)",
            component_name, version, bundle.file_count, content_hash[:12],
        )
        return bundle

    def _validate_structure(self, raw: dict[str, Any]) -> None:
        """Ensure the bundle has required fields."""
        required = ["component_name", "files"]
        for key in required:
            if key not in raw:
                raise ValueError(f"Bundle missing required field: '{key}'")

        if not isinstance(raw["files"], dict) or not raw["files"]:
            raise ValueError("Bundle 'files' must be a non-empty dict of filename -> content")

        name = raw["component_name"]
        if not isinstance(name, str) or not COMPONENT_NAME_RE.match(name):
            raise ValueError(
                f"Invalid component name '{name}': must be lowercase alphanumeric "
                f"with underscores, 2-64 chars, starting with a letter."
            )

        version = raw.get("version", "1.0.0")
        if not isinstance(version, str) or not VERSION_RE.match(version):
            raise ValueError(
                f"Invalid version {version!r}: letters, digits and . + _ -, "
                f"1-64 chars, starting with a letter or digit."
            )

        for filename, content in raw["files"].items():
            safe_relative_path(filename)
            if not isinstance(content, str):
                raise ValueError(f"File {filename!r}: content must be a string")

    def _refuse_private_refs(self, files: dict[str, str]) -> None:
        """Raise ValueError naming every file and pattern a private reference
        that slipped through the Matrix exporter matched."""
        found = [
            f"{filename}: {pattern.pattern}"
            for filename, content in sorted(files.items())
            for pattern in _PRIVATE_PATTERNS
            if pattern.search(content)
        ]
        if found:
            logger.warning("Refused bundle with private references: %s", found)
            raise ValueError(
                "Bundle contains private references and was not staged: "
                + "; ".join(found)
            )

    def _compute_hash(self, files: dict[str, str]) -> str:
        """Compute a deterministic SHA-256 hash of all files."""
        hasher = hashlib.sha256()
        for filename in sorted(files.keys()):
            hasher.update(filename.encode())
            hasher.update(files[filename].encode())
        return hasher.hexdigest()

    async def _stage_bundle(self, bundle: ExportBundle) -> Path:
        """Write the bundle to the staging directory."""
        bundle_dir = self.staging_dir / bundle.component_name / bundle.version
        bundle_dir.mkdir(parents=True, exist_ok=True)

        # Write source files
        src_dir = bundle_dir / "src"
        src_dir.mkdir(exist_ok=True)
        for filename, content in bundle.source_files.items():
            file_path = src_dir / safe_relative_path(filename)
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_text(content)

        # Write metadata
        meta_path = bundle_dir / "bundle.json"
        meta_path.write_text(json.dumps(bundle.to_dict(), indent=2))

        return bundle_dir

    async def list_staged(self) -> list[dict[str, Any]]:
        """List all staged bundles."""
        results = []
        if not self.staging_dir.exists():
            return results

        for comp_dir in sorted(self.staging_dir.iterdir()):
            if not comp_dir.is_dir():
                continue
            for ver_dir in sorted(comp_dir.iterdir()):
                meta_path = ver_dir / "bundle.json"
                if meta_path.exists():
                    results.append(json.loads(meta_path.read_text()))

        return results

    async def clear_staged(self, component_name: str, version: str) -> bool:
        """Remove a staged bundle after successful deployment.

        The name and version are checked as a bundle's are, so neither can
        name a directory outside the staging directory."""
        if not (isinstance(component_name, str) and COMPONENT_NAME_RE.match(component_name)
                and isinstance(version, str) and VERSION_RE.match(version)):
            logger.warning("Refused to clear staged bundle %r v%r", component_name, version)
            return False
        bundle_dir = self.staging_dir / component_name / version
        if bundle_dir.exists():
            shutil.rmtree(bundle_dir)
            logger.info("Cleared staged bundle: %s v%s", component_name, version)
            return True
        return False
