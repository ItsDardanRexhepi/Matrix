"""The bridge writes only inside its own directories, and deploys only what was approved.

Each test names a way the bridge pipeline (bridge/) used to go wrong:

* a bundle's file names and version were joined to the staging and runtime
  directories unchecked, so ``../`` or an absolute name wrote anywhere, and
  ``clear_staged`` removed whatever directory the version named;
* the exporter "stripped" a private reference by replacing only the matched
  text, so ``PRIVATE_KEY = "value"`` kept its value, and a ``DO_NOT_EXPORT``
  marker was removed before the sanitizer could block the file;
* the deployer's default runtime directory holds the platform's own services
  (defi/, staking/ ...): a component of that name overwrote the service's
  files, and ``rollback`` deleted the service directory;
* an approval of one component deployed any other, and a rejected request
  could still be approved with a valid code.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from bridge.approval_gate import ApprovalDecision, ApprovalGate, ApprovalStatus
from bridge.deployer import ComponentDeployer
from bridge.exporter import ComponentExporter, ExportBundle, safe_relative_path
from bridge.sanitizer import SanitizationResult, SanitizationValidator


def run(coro):
    return asyncio.run(coro)


def _bundle(name="widget", version="1.0.0", files=None, content_hash="h1"):
    return ExportBundle(component_name=name, version=version,
                        source_files=files or {"service.py": "VALUE = 1\n"},
                        metadata={}, content_hash=content_hash)


def _clean(name="widget"):
    return SanitizationResult(component_name=name, is_clean=True)


def _approved(name="widget", version="1.0.0", content_hash=""):
    return ApprovalDecision(component_name=name, version=version,
                            status=ApprovalStatus.APPROVED, content_hash=content_hash)


# ── the exporter ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("filename", [
    "../escape.py", "a/../../escape.py", "/etc/escape.py", "a\\b.py", "",
    "a//b.py", "./a.py", "_deployment.json",
])
def test_a_file_name_that_leaves_the_component_is_refused(tmp_path, filename):
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging"))
    with pytest.raises(ValueError):
        run(exporter.receive_bundle({"component_name": "widget",
                                     "files": {filename: "x = 1\n"}}))
    assert not (tmp_path / "escape.py").exists()
    assert not list((tmp_path / "staging").rglob("*.py"))


def test_a_sub_directory_inside_the_component_is_staged(tmp_path):
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging"))
    bundle = run(exporter.receive_bundle({"component_name": "widget", "version": "2.0",
                                          "files": {"lib/util.py": "x = 1\n"}}))
    assert (tmp_path / "staging" / "widget" / "2.0" / "src" / "lib" / "util.py").is_file()
    assert bundle.source_files == {"lib/util.py": "x = 1\n"}


@pytest.mark.parametrize("version", ["..", "../../victim", "1.0/../..", "", ".hidden", 3])
def test_a_version_that_names_another_directory_is_refused(tmp_path, version):
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging"))
    with pytest.raises(ValueError):
        run(exporter.receive_bundle({"component_name": "widget", "version": version,
                                     "files": {"a.py": "x = 1\n"}}))


def test_clear_staged_removes_nothing_outside_the_staging_directory(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging" / "inner"))
    assert run(exporter.clear_staged("widget", "../../../victim")) is False
    assert run(exporter.clear_staged("..", "x")) is False
    assert (victim / "keep.txt").exists()


@pytest.mark.parametrize("content", [
    'PRIVATE_KEY = "not-hex-but-secret"\n',
    "# DO_NOT_EXPORT\nsecret_algorithm = 1\n",
    "from x import MatrixSecurityLayer\n",
])
def test_a_private_reference_is_refused_not_laundered(tmp_path, content):
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging"))
    with pytest.raises(ValueError, match="private references"):
        run(exporter.receive_bundle({"component_name": "widget",
                                     "files": {"a.py": content}}))
    assert not list((tmp_path / "staging").rglob("a.py")), "a refused bundle was staged"


def test_a_clean_bundle_passes_the_exporter_and_the_sanitizer(tmp_path):
    exporter = ComponentExporter(staging_dir=str(tmp_path / "staging"))
    bundle = run(exporter.receive_bundle({"component_name": "widget",
                                          "files": {"a.py": "VALUE = 1\n"}}))
    assert run(SanitizationValidator().validate(bundle)).is_clean


# ── the deployer ──────────────────────────────────────────────────────────

def test_a_built_in_service_is_not_overwritten(tmp_path):
    service = tmp_path / "defi"
    service.mkdir()
    (service / "service.py").write_text("REAL = True\n")
    result = run(ComponentDeployer(runtime_dir=str(tmp_path)).deploy(
        _bundle("defi"), _clean("defi"), _approved("defi")))
    assert result.success is False and "not deployed by the bridge" in result.error
    assert (service / "service.py").read_text() == "REAL = True\n"


def test_rollback_removes_only_what_the_bridge_deployed(tmp_path):
    runtime = tmp_path / "services"
    service = runtime / "defi"
    service.mkdir(parents=True)
    (service / "service.py").write_text("REAL = True\n")
    deployer = ComponentDeployer(runtime_dir=str(runtime))
    assert run(deployer.rollback("defi")) is False
    assert run(deployer.rollback("..")) is False
    assert (service / "service.py").exists() and runtime.exists()

    assert run(deployer.deploy(_bundle(), _clean(), _approved())).success
    assert run(deployer.rollback("widget")) is True
    assert not (runtime / "widget").exists()


def test_a_file_name_that_leaves_the_component_is_not_deployed(tmp_path):
    runtime = tmp_path / "services"
    result = run(ComponentDeployer(runtime_dir=str(runtime)).deploy(
        _bundle(files={"../../escape.py": "x = 1\n"}), _clean(), _approved()))
    assert result.success is False
    assert not (tmp_path / "escape.py").exists()
    assert not (runtime / "widget").exists()


def test_a_redeploy_replaces_the_earlier_files(tmp_path):
    deployer = ComponentDeployer(runtime_dir=str(tmp_path))
    assert run(deployer.deploy(_bundle(files={"old.py": "x = 1\n"}), _clean(), _approved())).success
    second = _bundle(version="1.0.1", files={"new.py": "x = 2\n"}, content_hash="h2")
    assert run(deployer.deploy(second, _clean(), _approved(version="1.0.1"))).success
    files = sorted(p.name for p in (tmp_path / "widget").iterdir())
    assert files == ["_deployment.json", "new.py"]
    assert json.loads((tmp_path / "widget" / "_deployment.json").read_text())["version"] == "1.0.1"
    assert [d["component_name"] for d in run(deployer.get_deployed())] == ["widget"]
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")], "scratch left behind"


@pytest.mark.parametrize("approval", [
    _approved(name="other"),
    _approved(version="9.9.9"),
    _approved(content_hash="not-the-bundles-hash"),
])
def test_an_approval_deploys_only_the_bundle_it_names(tmp_path, approval):
    result = run(ComponentDeployer(runtime_dir=str(tmp_path)).deploy(
        _bundle(), _clean(), approval))
    assert result.success is False
    assert not (tmp_path / "widget").exists()


def test_a_sanitizer_result_for_another_component_does_not_clear_this_one(tmp_path):
    result = run(ComponentDeployer(runtime_dir=str(tmp_path)).deploy(
        _bundle(), _clean("other"), _approved()))
    assert result.success is False


def test_an_approval_with_the_bundles_hash_deploys(tmp_path):
    result = run(ComponentDeployer(runtime_dir=str(tmp_path)).deploy(
        _bundle(), _clean(), _approved(content_hash="h1")))
    assert result.success is True


# ── the approval gate ─────────────────────────────────────────────────────

class _Owner:
    def __init__(self):
        self.asked = 0

    async def authorize_owner_action(self, *args, **kwargs):
        self.asked += 1
        return {"authorized": True}


def _pending(gate: ApprovalGate, bundle: ExportBundle) -> ApprovalDecision:
    """Start request_approval and return its pending decision without waiting
    for the hour-long poll."""
    async def go():
        gate.POLL_INTERVAL = 0.001
        task = asyncio.ensure_future(gate.request_approval(bundle, _clean(bundle.component_name)))
        await asyncio.sleep(0.01)
        (decision,) = gate.get_pending()
        task.cancel()
        return decision
    return run(go())


def test_the_request_carries_the_bundles_hash_and_a_unique_id():
    gate = ApprovalGate()
    first = _pending(gate, _bundle(content_hash="h1"))
    gate.reject(first.request_id)
    second = _pending(gate, _bundle(content_hash="h1"))
    assert first.content_hash == "h1" == second.content_hash
    assert first.request_id != second.request_id
    assert gate._pending[first.request_id].status == ApprovalStatus.REJECTED


def test_a_rejected_request_cannot_then_be_approved():
    owner = _Owner()
    gate = ApprovalGate(owner_verification=owner)
    decision = _pending(gate, _bundle())
    gate.reject(decision.request_id, "no")
    after = run(gate.approve(decision.request_id, "apple", "0xw", "123456"))
    assert after.status == ApprovalStatus.REJECTED
    assert owner.asked == 0


def test_a_pending_request_is_approved_by_the_owner():
    owner = _Owner()
    gate = ApprovalGate(owner_verification=owner)
    decision = _pending(gate, _bundle())
    after = run(gate.approve(decision.request_id, "apple", "0xw", "123456"))
    assert after.status == ApprovalStatus.APPROVED and owner.asked == 1


def test_safe_relative_path_keeps_a_nested_name():
    assert str(safe_relative_path("lib/util.py")) == "lib/util.py"


# ── the iOS package says its routes are a plan ────────────────────────────

def test_the_ios_package_does_not_claim_routes_the_gateway_lacks(tmp_path):
    """MobileConverter lists four API routes and four Trinity routes per
    component. The gateway registers none of them; if it starts to, the
    manifest's routes_served_by_gateway (False) must be re-derived."""
    import re
    from pathlib import Path

    from bridge.mobile_converter import REQUIRED_COMPONENTS, MobileConverter

    root = Path(__file__).resolve().parent.parent
    literal_routes = set()
    for source in (root / "gateway").glob("*.py"):
        literal_routes |= set(re.findall(r'"(/api/v1/[^"\s{}]*)"', source.read_text(encoding="utf-8")))
    assert "/api/v1/iap/verify" in literal_routes, "the route scan reads nothing; re-derive it"

    runtime = tmp_path / "services"
    for name in REQUIRED_COMPONENTS:
        (runtime / name).mkdir(parents=True)
    converter = MobileConverter(runtime_dir=str(runtime), output_dir=str(tmp_path / "ios"))
    result = run(converter.package_all())
    assert result.components_packaged == len(REQUIRED_COMPONENTS), result.errors

    listed = set()
    for name in REQUIRED_COMPONENTS:
        config = json.loads((tmp_path / "ios" / name / "ios_config.json").read_text())
        listed |= {e["path"] for e in config["api_endpoints"]}
        listed |= {r["route"] for r in config["trinity_routes"]}
    assert not listed & literal_routes, sorted(listed & literal_routes)
    assert result.package_manifest["routes_served_by_gateway"] is False


@pytest.mark.parametrize("text", ["{not json", '{"a": 1}', "[1, 2]"])
def test_an_unreadable_manifest_is_kept_not_overwritten(tmp_path, text):
    from bridge.manifest import ManifestManager

    path = tmp_path / "manifest.json"
    path.write_text(text)
    manifest = ManifestManager(str(path))
    assert manifest.entries == []
    manifest.create_entry("widget", "1.0.0")
    (kept,) = tmp_path.glob("manifest.json.unreadable-*")
    assert kept.read_text() == text
    assert json.loads(path.read_text())[0]["component_name"] == "widget"
