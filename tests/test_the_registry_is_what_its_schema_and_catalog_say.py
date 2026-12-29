"""extensions/registry.json validates against extensions/schema.json, and a
component it calls available has something available to offer.

The schema's category list (core, finance, creative, ...) named none of the
categories the registry is built from, so 15 of its 17 components failed it,
and extensions/README.md's "Validate against schema.json" step could never
pass. The list is now the catalog's own (runtime/capabilities/catalog.py
CATEGORIES), and this test keeps the two together.

Two components, DeFi (Advanced) and Cross-chain, were served as
``"available": true`` while the catalog marks every action they carry
unavailable. The registry is what the MTRX app reads to show a component as
operational, so a component with nothing available is not one.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from runtime.capabilities.catalog import CAPABILITIES, CATEGORIES

_DIR = Path(__file__).resolve().parents[1] / "extensions"
_REGISTRY = json.loads((_DIR / "registry.json").read_text())
_SCHEMA = json.loads((_DIR / "schema.json").read_text())


def test_the_registry_validates_against_its_schema():
    jsonschema = pytest.importorskip("jsonschema")
    jsonschema.Draft202012Validator.check_schema(_SCHEMA)
    errors = sorted(jsonschema.Draft202012Validator(_SCHEMA).iter_errors(_REGISTRY),
                    key=lambda e: list(e.path))
    assert [f"{list(e.path)}: {e.message}" for e in errors] == []


def test_the_schema_names_the_catalogs_categories():
    enum = _SCHEMA["$defs"]["component"]["properties"]["category"]["enum"]
    assert enum == [c["id"] for c in CATEGORIES]


def test_every_component_names_a_catalog_category_and_tier():
    categories = {c["id"] for c in CATEGORIES}
    tiers = set(_SCHEMA["$defs"]["component"]["properties"]["min_tier"]["enum"])
    for comp in _REGISTRY["components"]:
        assert comp["category"] in categories, comp["id"]
        assert comp["min_tier"] in tiers, comp["id"]


def test_a_component_called_available_carries_an_available_action():
    available = {c["action"]: c["available"] for c in CAPABILITIES}
    lying = [comp["id"] for comp in _REGISTRY["components"]
             if comp["available"]
             and not any(available.get(a, False) for a in comp["gateway_actions"])]
    assert lying == []


def test_the_counts_the_registry_states_are_its_own():
    comps = _REGISTRY["components"]
    assert _REGISTRY["total_categories"] == len(comps)
    assert _REGISTRY["total_capabilities"] == sum(c["capability_count"] for c in comps)
    for comp in comps:
        assert comp["capability_count"] == len(comp["gateway_actions"]), comp["id"]
