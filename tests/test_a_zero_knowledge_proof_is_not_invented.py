"""A zero-knowledge proof the platform did not compute is not reported as one.

`PrivacyService.generate_zk_proof` — the target of the `zk_proof_generate`
action — took a prover and a statement and returned

    {"status": "generated", "proof_hash": f"0x{uuid4().hex}", "verifiable": True}

without evaluating the statement, reading the witness, or running any proof
system. The "proof" was a random hex string; nothing could verify it, and the
record said it was verifiable. `generated` is a real-outcome status, and the
action is in the state-modifying set, so the dispatcher attested that a proof
had been generated and announced nothing only because the privacy service never
publishes. It is the deletion executor's pair again (NEW-38): an invented
operation and a record certifying it.

It escaped the uuid-mint shape detector (tests/test_uuid_mint_fabrication_shape.py)
because it never writes the record into service state, which that detector
requires.

Why a refusal and not a delegation to `did_identity`'s `ZKPVerifier`: that class
evaluates private data the CALLER supplies and HMACs the verdict with a key only
this process holds. Anyone can claim any balance, and only this gateway can check
the result, so it is neither zero-knowledge nor a proof a verifier could check.
Routing `zk_proof_generate` there would replace a random string with a gateway
digest of a self-asserted claim, still called a zero-knowledge proof.

RE-ENABLE BAR: a real proof system (a circuit, a prover, and a verifier a third
party can run), with a test that verifies the proof outside this process.
"""

from __future__ import annotations

import json

import pytest

from runtime.blockchain.services.privacy.service import PrivacyService
from runtime.blockchain.services.service_dispatcher import (
    ACTION_MAP,
    ServiceDispatcher,
    _outcome_is_real,
)
from runtime.capabilities import catalog
from runtime.chat.intent_actions import INTENT_ACTION_MAP


async def test_the_service_returns_no_proof():
    result = await PrivacyService().generate_zk_proof(
        prover="0xA", statement="balance > 1000", witness={"balance": 5000},
    )

    assert result["status"] == "error"
    assert result["error_category"] == "not_implemented"
    assert result["success"] is False
    assert result["proof"] is None
    assert result["verifiable"] is False
    assert "proof_hash" not in result, "a proof identifier was minted for no proof"
    assert not _outcome_is_real(result), "the refusal reads as an outcome"


async def test_the_refusal_names_nothing_from_the_witness():
    """A refusal that echoed the private inputs back would leak the very data a
    zero-knowledge proof exists to keep private."""
    result = await PrivacyService().generate_zk_proof(
        prover="0xA", statement="balance > 1000", witness={"balance": 98765},
    )

    assert "98765" not in json.dumps(result)


async def test_the_action_is_not_attested_as_done():
    d = ServiceDispatcher({})
    attested: list[str] = []
    declined: list[str] = []

    async def _spy_attest(action, *_a, **_k):
        attested.append(action)

    async def _spy_refusal(action, *_a, **_k):
        declined.append(action)

    d._attest_action = _spy_attest
    d._attest_refusal = _spy_refusal

    raw = await d.execute(
        "zk_proof_generate",
        params={"prover": "0xA", "statement": "balance > 1000"},
    )

    assert attested == [], "an invented proof was attested as generated"
    assert declined == ["zk_proof_generate"], "the refusal left no record"
    assert "proof_hash" not in raw


def test_the_catalog_does_not_offer_it():
    rows = [c for c in catalog.CAPABILITIES if c["id"] == "zk_proof_generate"]
    assert rows, "the catalog row is gone; this test would pass vacuously"
    assert all(not row["available"] for row in rows)


def test_trinity_is_not_told_to_dispatch_it():
    guide = INTENT_ACTION_MAP["zk_proof_generate"]
    assert guide.get("unavailable") is True
    assert "action_name" not in guide, "the model can still dispatch it"
    assert "NOT AVAILABLE" in guide["description"]


def test_the_action_still_answers_rather_than_vanishing():
    """Kept in ACTION_MAP so a caller (extensions/registry.json advertises it,
    and the iOS client caches that registry) gets the refusal above instead of
    "Unknown action"."""
    assert ACTION_MAP["zk_proof_generate"] == ("privacy", "generate_zk_proof")
