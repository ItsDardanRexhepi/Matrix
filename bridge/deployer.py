"""
Component Deployer — writes approved components into the runtime service directory.

Only deploys components that have:
    1. Passed sanitization (is_clean == True), in a result for this component
    2. Been approved by Dardan (ApprovalStatus.APPROVED), in a decision that
       names this component and version (and, when the decision carries one,
       this content hash): an approval of one component deploys no other

It writes only into a directory the bridge owns: a component whose directory
already exists under the runtime directory without a _deployment.json (a
built-in service such as defi/ under the default runtime/blockchain/services)
is refused rather than overwritten, and rollback removes only a directory
with a _deployment.json. A file name must stay inside the component's
directory (bridge.exporter.safe_relative_path).

It does not look for a manifest entry: bridge/manifest.py is not imported here.

Deployment writes the component's files, and a _deployment.json, into the
runtime service directory, and hashes a record of the deployment with sha256.
It does not add the component to the service registry, whose map of services
is fixed in its source, and it signs, sends and attests nothing: the result's
`attested` stays False, and the hash is its `record_hash`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bridge.approval_gate import ApprovalDecision, ApprovalStatus
from bridge.exporter import COMPONENT_NAME_RE, ExportBundle, safe_relative_path
from bridge.sanitizer import SanitizationResult

logger = logging.getLogger(__name__)


@dataclass
class DeploymentResult:
    """Result of a component deployment."""
    component_name: str
    version: str
    deployment_id: str
    success: bool
    deployed_at: float = field(default_factory=time.time)
    target_path: str = ""
    error: str = ""
    attested: bool = False         # nothing in the bridge attests
    attestation_uid: str = ""
    record_hash: str = ""          # sha256 of the deployment's record

    def to_dict(self) -> dict[str, Any]:
        return {
            "component_name": self.component_name,
            "version": self.version,
            "deployment_id": self.deployment_id,
            "success": self.success,
            "deployed_at": self.deployed_at,
            "target_path": self.target_path,
            "error": self.error,
            "attested": self.attested,
            "attestation_uid": self.attestation_uid,
            "record_hash": self.record_hash,
        }


class ComponentDeployer:
    """Writes approved, sanitized components into the runtime service directory.

    Usage::

        deployer = ComponentDeployer(runtime_dir="runtime/blockchain/services")
        result = await deployer.deploy(bundle, sanitizer_result, approval)
        if result.success:
            # The component's files are written; the service registry does not list it
            ...
    """

    def __init__(
        self,
        runtime_dir: str = "runtime/blockchain/services",
        notifier=None,
    ):
        self.runtime_dir = Path(runtime_dir)
        self.notifier = notifier

    async def deploy(
        self,
        bundle: ExportBundle,
        sanitizer_result: SanitizationResult,
        approval: ApprovalDecision,
    ) -> DeploymentResult:
        """Write a component's files into the runtime service directory.

        Guards:
            - Sanitizer must have passed (is_clean == True)
            - Approval must be APPROVED

        Args:
            bundle: The validated component bundle.
            sanitizer_result: Sanitizer result (must be clean).
            approval: Dardan's approval decision (must be approved).

        Returns:
            DeploymentResult indicating success or failure.
        """
        deployment_id = self._generate_deployment_id(bundle)

        def refused(error: str) -> DeploymentResult:
            logger.error(error)
            return DeploymentResult(
                component_name=bundle.component_name,
                version=bundle.version,
                deployment_id=deployment_id,
                success=False,
                error=error,
            )

        # Guard: the sanitizer result and the approval are for this bundle
        if sanitizer_result.component_name != bundle.component_name:
            return refused(
                f"Cannot deploy {bundle.component_name}: the sanitizer result is "
                f"for {sanitizer_result.component_name!r}"
            )
        if (approval.component_name, approval.version) != (bundle.component_name, bundle.version):
            return refused(
                f"Cannot deploy {bundle.component_name} v{bundle.version}: the approval "
                f"is for {approval.component_name!r} v{approval.version!r}"
            )
        approved_hash = getattr(approval, "content_hash", "")
        if approved_hash and approved_hash != bundle.content_hash:
            return refused(
                f"Cannot deploy {bundle.component_name}: its content changed after "
                f"approval (approved {approved_hash[:16]}, bundle {bundle.content_hash[:16]})"
            )

        # Guard: sanitizer must pass
        if not sanitizer_result.is_clean:
            error = (
                f"Cannot deploy {bundle.component_name}: "
                f"sanitizer found {len(sanitizer_result.violations)} violations"
            )
            logger.error(error)
            return DeploymentResult(
                component_name=bundle.component_name,
                version=bundle.version,
                deployment_id=deployment_id,
                success=False,
                error=error,
            )

        # Guard: must be approved
        if approval.status != ApprovalStatus.APPROVED:
            error = (
                f"Cannot deploy {bundle.component_name}: "
                f"approval status is {approval.status.value}"
            )
            logger.error(error)
            return DeploymentResult(
                component_name=bundle.component_name,
                version=bundle.version,
                deployment_id=deployment_id,
                success=False,
                error=error,
            )

        # Deploy to runtime directory
        try:
            target_path = await self._install_component(bundle)
        except Exception as exc:
            error = f"Installation failed for {bundle.component_name}: {exc}"
            logger.exception(error)
            return DeploymentResult(
                component_name=bundle.component_name,
                version=bundle.version,
                deployment_id=deployment_id,
                success=False,
                error=error,
            )

        result = DeploymentResult(
            component_name=bundle.component_name,
            version=bundle.version,
            deployment_id=deployment_id,
            success=True,
            target_path=str(target_path),
        )

        # Hash the deployment's record. Nothing is attested: `attested` stays
        # False and `attestation_uid` empty.
        try:
            result.record_hash = await self._hash_deployment_record(bundle, deployment_id)
        except Exception as exc:
            logger.warning(
                "Hashing the deployment record failed for %s (non-blocking): %s",
                bundle.component_name, exc,
            )

        # Notify the owner (SMS, best-effort) — Telegram is gone.
        if self.notifier:
            try:
                await self.notifier.broadcast(
                    (
                        f"Component deployed successfully\n"
                        f"Name: {bundle.component_name}\n"
                        f"Version: {bundle.version}\n"
                        f"Deployment ID: {deployment_id}\n"
                        f"EAS Attested: {result.attested}"
                    ),
                    level="info",
                    channels=["sms"],
                )
            except Exception:
                logger.exception("Owner deploy notification failed (non-blocking)")

        logger.info(
            "Deployed %s v%s -> %s (id=%s, attested=%s)",
            bundle.component_name, bundle.version,
            target_path, deployment_id, result.attested,
        )

        return result

    async def _install_component(self, bundle: ExportBundle) -> Path:
        """Write component files to the runtime services directory.

        The files are written to a scratch directory beside the target and
        moved into place once all are written, so a failed write leaves an
        earlier deployment as it was. A redeploy replaces the earlier
        deployment's files, so a file the new version dropped does not linger.
        Raises ValueError for a name or file name that would leave the
        component's directory, and FileExistsError for a directory the bridge
        did not deploy.
        """
        if not COMPONENT_NAME_RE.match(bundle.component_name or ""):
            raise ValueError(f"invalid component name {bundle.component_name!r}")
        paths = {filename: safe_relative_path(filename) for filename in bundle.source_files}

        component_dir = self.runtime_dir / bundle.component_name
        if component_dir.exists() and not self._is_bridge_deployment(component_dir):
            raise FileExistsError(
                f"{component_dir} exists and was not deployed by the bridge "
                f"(no _deployment.json); refusing to overwrite it"
            )

        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        scratch = self.runtime_dir / f".{bundle.component_name}.{uuid.uuid4().hex}.tmp"
        try:
            scratch.mkdir()
            for filename, content in bundle.source_files.items():
                file_path = scratch / paths[filename]
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(content)
            self._write_deployment_meta(scratch, bundle)

        except BaseException:
            shutil.rmtree(scratch, ignore_errors=True)
            raise

        previous = None
        if component_dir.exists():
            previous = scratch.with_name(scratch.name + ".old")
            component_dir.rename(previous)
        try:
            scratch.rename(component_dir)
        except BaseException:
            if previous is not None:
                previous.rename(component_dir)  # the earlier deployment stays
            shutil.rmtree(scratch, ignore_errors=True)
            raise
        if previous is not None:
            shutil.rmtree(previous, ignore_errors=True)

        return component_dir

    @staticmethod
    def _is_bridge_deployment(component_dir: Path) -> bool:
        return component_dir.is_dir() and (component_dir / "_deployment.json").is_file()

    @staticmethod
    def _write_deployment_meta(component_dir: Path, bundle: ExportBundle) -> None:
        meta = {
            "component_name": bundle.component_name,
            "version": bundle.version,
            "content_hash": bundle.content_hash,
            "deployed_at": time.time(),
            "file_count": bundle.file_count,
        }
        (component_dir / "_deployment.json").write_text(json.dumps(meta, indent=2))

    async def _hash_deployment_record(
        self,
        bundle: ExportBundle,
        deployment_id: str,
    ) -> str:
        """Hash a record of this deployment with sha256.

        The record names the bridge's schema constant (empty) and the NeoSafe
        address as the attester an attestation would use, but nothing signs,
        sends or attests it: no EAS contract is called.

        Returns:
            The record's sha256 as 0x-prefixed hex.
        """
        from bridge import EAS_CONTRACT, EAS_SCHEMA_UID, NEOSAFE_ADDRESS

        # The record an attestation would carry
        attestation_data = {
            "schema_uid": EAS_SCHEMA_UID,
            "attester": NEOSAFE_ADDRESS,
            "component": bundle.component_name,
            "version": bundle.version,
            "content_hash": bundle.content_hash,
            "deployment_id": deployment_id,
            "note": "bridge-validated and Dardan-approved",
            "timestamp": int(time.time()),
        }

        # The record's sha256
        uid_hash = hashlib.sha256(
            json.dumps(attestation_data, sort_keys=True).encode()
        ).hexdigest()

        logger.info(
            "Deployment record hashed, not attested: schema=%s, attester=%s, hash=%s",
            EAS_SCHEMA_UID, NEOSAFE_ADDRESS, uid_hash[:16],
        )

        return f"0x{uid_hash}"

    def _generate_deployment_id(self, bundle: ExportBundle) -> str:
        """Generate a deterministic deployment ID based on content hash."""
        raw = f"{bundle.component_name}:{bundle.version}:{bundle.content_hash}"
        return hashlib.sha256(raw.encode()).hexdigest()[:24]

    async def rollback(self, component_name: str) -> bool:
        """Remove a deployed component from the runtime (rollback).

        Args:
            component_name: Name of the component to remove.

        Only a directory the bridge deployed (one with a _deployment.json) is
        removed: a built-in service's directory under the same runtime
        directory, or a name such as ``..``, is refused.

        Returns:
            True if the component was found and removed.
        """
        if not isinstance(component_name, str) or not COMPONENT_NAME_RE.match(component_name):
            logger.warning("Refused rollback of invalid component name %r", component_name)
            return False
        component_dir = self.runtime_dir / component_name
        if component_dir.exists() and not self._is_bridge_deployment(component_dir):
            logger.warning(
                "Refused rollback of %s: not deployed by the bridge (no _deployment.json)",
                component_dir,
            )
            return False
        if component_dir.exists():
            shutil.rmtree(component_dir)
            logger.info("Rolled back component: %s", component_name)
            return True
        logger.warning("Component not found for rollback: %s", component_name)
        return False

    async def get_deployed(self) -> list[dict[str, Any]]:
        """List all deployed components with their metadata."""
        results = []
        if not self.runtime_dir.exists():
            return results

        for comp_dir in sorted(self.runtime_dir.iterdir()):
            if comp_dir.name.startswith("."):
                continue  # a deployment still being written
            meta_path = comp_dir / "_deployment.json"
            if meta_path.exists():
                results.append(json.loads(meta_path.read_text()))

        return results
