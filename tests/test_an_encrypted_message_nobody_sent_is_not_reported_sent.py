"""An encrypted message the platform did not send is not reported as sent.

`SocialService.send_encrypted_message` — the target of the `message_encrypt`
action — returned `{"status": "sent", "encrypted": True, "content_hash":
"0x<random uuid>"}`. It contacted no XMTP client, encrypted nothing, stored
nothing a recipient could read, and its content hash was a second uuid4, not a
hash of the content. `sent` is a real-outcome status, so the dispatcher
attested a delivery that did not happen, and the intent guide had the model
tell the user "Only Alice can read it" about a message Alice never received.

It was the first of the two instances frozen in tests/test_fake_delivery_detector.py
(D7); that inventory now shrinks by one.

The gateway already answered `POST /api/v1/social/message/send` with an honest
501 rather than repointing it here, for exactly this reason (gateway/service_routes.py
`_handle_social_message_send`). The action surface now gives the same answer.

RE-ENABLE BAR: a real XMTP (or equivalent) client that encrypts to the
recipient's key and hands the envelope to the network, with a test that reads
the message back as the recipient.
"""

from __future__ import annotations

import json

from runtime.blockchain.services.service_dispatcher import (
    ACTION_MAP,
    ServiceDispatcher,
    _outcome_is_real,
)
from runtime.blockchain.services.social.service import SocialService
from runtime.capabilities import catalog
from runtime.chat.intent_actions import INTENT_ACTION_MAP

SENDER = "0x" + "a" * 40
RECIPIENT = "0x" + "b" * 40


async def test_the_service_does_not_say_it_sent_anything():
    result = await SocialService({}).send_encrypted_message(
        sender=SENDER, recipient=RECIPIENT, content="meet me at nine",
    )

    assert result["status"] == "error"
    assert result["error_category"] == "not_implemented"
    assert result["success"] is False
    assert result["sent"] is False
    assert result["encrypted"] is False
    assert "content_hash" not in result, "a hash was minted for content nobody hashed"
    assert not _outcome_is_real(result), "the refusal reads as an outcome"


async def test_the_refusal_does_not_repeat_the_message():
    """The text was meant for one recipient; a refusal that echoed it would put
    it in every log and response the refusal passes through."""
    result = await SocialService({}).send_encrypted_message(
        sender=SENDER, recipient=RECIPIENT, content="the vault code is 7731",
    )

    assert "7731" not in json.dumps(result)


async def test_the_action_is_not_attested_as_delivered():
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
        "message_encrypt",
        params={"sender": SENDER, "recipient": RECIPIENT, "content": "hi"},
        caller_identity=SENDER,
    )

    assert attested == [], "a message nobody sent was attested as sent"
    assert declined == ["message_encrypt"], "the refusal left no record"
    assert '"sent": true' not in raw.lower()


def test_the_catalog_does_not_offer_it():
    rows = [c for c in catalog.CAPABILITIES if c["id"] == "message_encrypt"]
    assert rows, "the catalog row is gone; this test would pass vacuously"
    assert all(not row["available"] for row in rows)


def test_trinity_is_not_told_to_dispatch_it():
    guide = INTENT_ACTION_MAP["message_encrypt"]
    assert guide.get("unavailable") is True
    assert "action_name" not in guide, "the model can still dispatch it"
    assert "NOT AVAILABLE" in guide["description"]


def test_the_action_still_answers_rather_than_vanishing():
    assert ACTION_MAP["message_encrypt"] == ("social", "send_encrypted_message")
