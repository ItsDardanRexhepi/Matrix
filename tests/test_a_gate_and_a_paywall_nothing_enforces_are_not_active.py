"""A token gate nothing enforces and a paywall nothing charges are not "active".

`SocialService.create_token_gate` (action `social_gate`) and
`SocialService.setup_monetization` (action `creator_monetize`) each minted an
id, set `"status": "active"` and returned — storing nothing, and with nothing
anywhere in the platform that reads a gate before serving content or charges a
subscriber. `active` is a real-outcome status and both actions are
state-modifying, so the dispatcher attested a gate and a paywall that existed
nowhere, and the intent guides had the model tell the user "Non-holders will
see that it's locked" and "Subscribers pay on-chain and get continuous access".

The gateway already answers `POST /api/v1/social/gate` with an honest 501 for
the same reason (gateway/service_routes.py `_handle_social_gate`). The action
surface now gives the same answer.

Why not store them and say `recorded_unsettled`: a stored gate that no read
path consults is still a lock that opens for everyone, and a monetization
record no charge path reads still implies earnings. The honest answer is that
neither exists yet.

RE-ENABLE BAR: a content read that checks the gate (with a test where a wallet
below the balance is refused), and a charge path for monetization (outside this
helper's remit — payments).
"""

from __future__ import annotations

import pytest

from runtime.blockchain.services.service_dispatcher import (
    ACTION_MAP,
    ServiceDispatcher,
    _outcome_is_real,
)
from runtime.blockchain.services.social.service import SocialService
from runtime.capabilities import catalog
from runtime.chat.intent_actions import INTENT_ACTION_MAP

CREATOR = "0x" + "c" * 40

CALLS = {
    "social_gate": ("create_token_gate", {
        "creator": CREATOR, "token_address": "0x" + "1" * 40,
        "min_balance": 100.0, "resource": "post_1"}),
    "creator_monetize": ("setup_monetization", {
        "creator": CREATOR, "monetization_type": "subscription",
        "params": {"price": 10.0}}),
}


@pytest.mark.parametrize("action", sorted(CALLS))
async def test_the_service_does_not_say_it_is_active(action):
    method, params = CALLS[action]
    result = await getattr(SocialService({}), method)(**params)

    assert result["status"] == "error"
    assert result["error_category"] == "not_implemented"
    assert result["active"] is False
    assert "id" not in result, "an id was minted for something that exists nowhere"
    assert not _outcome_is_real(result)


@pytest.mark.parametrize("action", sorted(CALLS))
async def test_the_action_is_not_attested(action):
    _method, params = CALLS[action]
    d = ServiceDispatcher({})
    attested: list[str] = []
    declined: list[str] = []

    async def _spy_attest(a, *_x, **_k):
        attested.append(a)

    async def _spy_refusal(a, *_x, **_k):
        declined.append(a)

    d._attest_action = _spy_attest
    d._attest_refusal = _spy_refusal

    await d.execute(action, params=params, caller_identity=CREATOR)

    assert attested == [], f"{action} was attested as done"
    assert declined == [action], "the refusal left no record"


@pytest.mark.parametrize("action", sorted(CALLS))
def test_the_catalog_does_not_offer_it(action):
    rows = [c for c in catalog.CAPABILITIES if c["id"] == action]
    assert rows, "the catalog row is gone; this test would pass vacuously"
    assert all(not row["available"] for row in rows)


@pytest.mark.parametrize("action", sorted(CALLS))
def test_trinity_is_not_told_to_dispatch_it(action):
    guide = INTENT_ACTION_MAP[action]
    assert guide.get("unavailable") is True
    assert "action_name" not in guide
    assert "NOT AVAILABLE" in guide["description"]


@pytest.mark.parametrize("action", sorted(CALLS))
def test_the_action_still_answers_rather_than_vanishing(action):
    assert ACTION_MAP[action] == ("social", CALLS[action][0])
