"""A batch the platform says it tracked is on its products' provenance chains.

`SupplyChainService.track_batch` (action `batch_track`) minted `batch_{uuid4}`
and answered `"status": "tracked"` without writing anything: no product's chain
gained an event, no batch was kept, and the product ids were never looked up,
so a batch of ids that name no product was "tracked" too. `tracked` is a
real-outcome status and the action is state-modifying, so the dispatcher
attested a tracking event that existed nowhere.

Built true rather than refused, because the service already keeps the record
this needs: each registered product's hash-linked provenance chain. A tracked
batch now appends one `batch_tracked` event to each registered product's chain
(read back by `track()`), keeps the batch's membership, and names the ids that
are not registered products. A batch with no registered product records
nothing and answers `not_found`.

Second defect, same file: `log_event` appended an event with no `status`, and
`track()` and `transfer_custody()` read `chain[-1]["status"]`, so the first
custom event logged on a product made both raise KeyError for that product
from then on. A logged event now carries the product's current status forward,
the way `transfer_custody` already does.
"""

from __future__ import annotations

import pytest

from runtime.blockchain.services.service_dispatcher import _outcome_is_real
from runtime.blockchain.services.supply_chain.service import SupplyChainService

MAKER = "0x" + "a" * 40


@pytest.fixture
def svc():
    return SupplyChainService({})


async def _register(svc, name="widget"):
    out = await svc.register_product(MAKER, {"name": name, "sku": name})
    assert out["status"] == "registered", out
    return out["product_id"]


async def test_each_registered_product_gets_the_event(svc):
    a = await _register(svc, "a")
    b = await _register(svc, "b")

    out = await svc.track_batch("batch_1", [a, b], location="Rotterdam", handler=MAKER)

    assert out["status"] == "tracked"
    assert sorted(out["tracked_products"]) == sorted([a, b])
    assert out["not_found"] == []
    for pid in (a, b):
        chain = (await svc.track(pid))["provenance_chain"]
        last = chain[-1]
        assert last["event"] == "batch_tracked"
        assert last["batch_id"] == "batch_1"
        assert last["location"] == "Rotterdam"
        assert last["previous_hash"] == chain[-2]["hash"], "the event is not linked into the chain"


async def test_the_chain_stays_valid_after_the_event(svc):
    a = await _register(svc)
    await svc.track_batch("batch_1", [a], location="Rotterdam")

    tracked = await svc.track(a)
    assert tracked["chain_integrity"]["valid"] is True, tracked["chain_integrity"]


async def test_unknown_ids_are_named_not_tracked(svc):
    a = await _register(svc)

    out = await svc.track_batch("batch_1", [a, "prod_nope"])

    assert out["tracked_products"] == [a]
    assert out["not_found"] == ["prod_nope"]


async def test_a_batch_of_nothing_is_not_tracked(svc):
    out = await svc.track_batch("batch_ghost", ["prod_nope", "prod_nada"])

    assert out["status"] == "not_found"
    assert out["tracked_products"] == []
    assert not _outcome_is_real(out), "a batch that recorded nothing would be attested"


async def test_the_batch_is_kept(svc):
    a = await _register(svc)
    await svc.track_batch("batch_1", [a], location="Rotterdam")

    assert svc.get_batch("batch_1")["product_ids"] == [a]
    assert svc.get_batch("batch_none") is None


async def test_a_logged_event_does_not_break_the_product(svc):
    a = await _register(svc)
    await svc.log_event(a, "inspection", {"ok": True}, handler=MAKER)

    tracked = await svc.track(a)
    assert tracked["current_status"] == "manufactured"

    moved = await svc.transfer_custody(a, MAKER, "0x" + "b" * 40)
    assert moved["status"] == "transferred", moved
