"""An AI inference the platform did not check is not reported as verified.

`AgentIdentityService.verify_inference` — the target of `ai_inference_verify` —
returned `{"status": "verified", "valid": True}` for any agent id and any pair
of hashes. It looked nothing up and compared nothing: the platform keeps no
record of an inference, a model's outputs or an attestation over them, so there
was nothing it could have compared against. The intent guide had the model tell
the user "I'll check the cryptographic attestation".

Named and left open by tests/test_a_trade_that_moved_nothing_is_not_settled.py
("agent_identity.verify_inference answers `verified` and `valid: True` without
checking anything"); closed here.

The action is a read (runtime/security/vocabulary.py), so nothing was attested;
the harm was the verdict itself, handed to someone deciding whether to trust a
model's output.

RE-ENABLE BAR: a stored, signed record of the inference (or a verifiable
computation proof) that the check reads, with a test where a tampered output
hash is answered invalid.
"""

from __future__ import annotations

from runtime.blockchain.services.agent_identity.service import AgentIdentityService
from runtime.blockchain.services.service_dispatcher import ACTION_MAP, _outcome_is_real
from runtime.chat.intent_actions import INTENT_ACTION_MAP


async def _verify(**kw):
    return await AgentIdentityService({}).verify_inference(**kw)


async def test_no_inference_is_called_valid():
    result = await _verify(agent_id="agent_x", input_hash="0x01", output_hash="0x02")

    assert result["status"] == "error"
    assert result["error_category"] == "not_implemented"
    assert result["valid"] is None, "a verdict was given on nothing"
    assert result["verified"] is False
    assert not _outcome_is_real(result)


async def test_two_different_outputs_get_the_same_non_answer():
    """The old method called every output valid, so a tampered one and an
    honest one were indistinguishable. Neither gets a verdict now."""
    a = await _verify(agent_id="agent_x", input_hash="0x01", output_hash="0xaaaa")
    b = await _verify(agent_id="agent_x", input_hash="0x01", output_hash="0xbbbb")

    assert a["valid"] is None and b["valid"] is None


def test_trinity_is_not_told_to_dispatch_it():
    guide = INTENT_ACTION_MAP["ai_inference_verify"]
    assert guide.get("unavailable") is True
    assert "action_name" not in guide
    assert "NOT AVAILABLE" in guide["description"]


def test_the_action_still_answers_rather_than_vanishing():
    assert ACTION_MAP["ai_inference_verify"] == ("agent_identity", "verify_inference")
