"""Trinity is not told that a record this platform keeps in-process is on-chain.

The intent guides in runtime/chat/intent_actions.py are what the model reads
before it speaks. Nine of them told it to promise the user something the action
does not do, and the model repeats a guide's example almost word for word:

    social_post          "Publish a post on-chain — censorship-resistant and
                          permanently recorded" / "once it's on-chain, nobody can
                          take it down"   — SocialService.publish_post appends to
                          an in-process list.
    provenance_log       "This is now permanently recorded on-chain"
                          — SupplyChainService.log_event appends to an
                          in-process chain.
    community_create     "Membership is verified on-chain in real time"
                          — create_community stores the rule; nothing checks a
                          balance.
    authenticity_verify  "check that against the on-chain record" / "tracing its
                          full provenance on-chain" — verify_authenticity reads
                          the in-process provenance chain.
    custody_transfer     "... on-chain" — transfer_custody writes the same chain.
    game_asset_mint      "You'll own it on-chain and can use it in any compatible
                          game" — GamingService.mint_game_asset writes a dict.
    rwa_tokenize /       "a digital representation of your property on-chain" /
    tokenize_asset       "Tokenize a real-world asset on-chain" —
                          RWAService.tokenize_asset writes a dict; no contract.
    create_subscription_plan  "Create a new on-chain subscription plan" —
                          SubscriptionService.create_plan writes a dict.

The check below reads the guide text, and a second one reads the target method
itself, so a guide cannot be made truthful by the method quietly gaining a chain
call it never makes (or lose this check by gaining one it does make).
"""

from __future__ import annotations

import importlib
import inspect
import re

import pytest

from runtime.blockchain.services.registry import _PACKAGE, _SERVICE_MAP
from runtime.blockchain.services.service_dispatcher import ACTION_MAP
from runtime.chat.intent_actions import INTENT_ACTION_MAP

LOCAL_ONLY = (
    "social_post", "provenance_log", "community_create", "authenticity_verify",
    "custody_transfer", "game_asset_mint", "rwa_tokenize", "tokenize_asset",
    "create_subscription_plan",
)

PROMISE = re.compile(
    r"on-chain|onchain|on chain|censorship|permanently recorded|nobody can take it down"
    r"|verified on-chain|own it on-chain",
    re.IGNORECASE,
)
# Words that say the platform's answer is NOT on-chain are fine to keep.
NEGATED = re.compile(r"not (?:written |minted )?(?:as an )?on-chain|rather than written on-chain"
                     r"|nothing is written on-chain|not minted as an on-chain", re.IGNORECASE)

# What a method that really reaches a chain contains.
CHAIN_TOUCH = re.compile(
    r"send_transaction|functions\.|load_contract|not_deployed_response|is_placeholder"
    r"|recorded_unsettled|web3")


def _said(guide: dict) -> str:
    """What the model is told to say: the description, the follow-up, and
    Trinity's lines of the example. The user's lines may ask for anything."""
    example = "\n".join(
        line for line in str(guide.get("example_conversation", "")).splitlines()
        if not line.lstrip().startswith("User:"))
    text = " ".join([str(guide.get("description", "")), example, str(guide.get("follow_up", ""))])
    return NEGATED.sub("", text)


def _method_source(action: str) -> str:
    service, method = ACTION_MAP[action]
    rel, cls = _SERVICE_MAP[service]
    klass = getattr(importlib.import_module(rel, package=_PACKAGE), cls)
    return inspect.getsource(getattr(klass, method))


@pytest.mark.parametrize("action", LOCAL_ONLY)
def test_the_guide_promises_nothing_on_chain(action):
    found = PROMISE.findall(_said(INTENT_ACTION_MAP[action]))
    assert not found, f"{action}'s guide still tells the model to promise {found}"


@pytest.mark.parametrize("action", LOCAL_ONLY)
def test_the_method_still_keeps_only_a_local_record(action):
    """Premise. If this fails the method changed: re-read it, and if it now
    really writes to a chain, the guide may say so again."""
    assert not CHAIN_TOUCH.search(_method_source(action)), (
        f"{action}'s target method now names a chain path; re-adjudicate its guide")
