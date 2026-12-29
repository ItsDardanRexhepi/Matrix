"""What the wallet and on-chain importers share.

``wallet_address`` checks an address before it is sent to an API or used to
name a file: each importer named its output after ``address[:10]``, so two
addresses sharing their first ten characters wrote one file, and
``--address ../../x`` wrote outside the output directory. A file is now named
after the whole address, lowercased.

``FetchError`` is what a fetch raises when the API refused or could not be
reached. Each fetch used to log the failure and return ``[]``, which the
command reported as "no names/NFTs/votes found" with exit status 0, the same
answer as an address that has none; OpenSea's kept the pages it had read
before a failure and wrote them as the address's NFTs.
"""
from __future__ import annotations

import argparse
import re

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")


class FetchError(RuntimeError):
    """The API refused the request or could not be reached."""


def wallet_address(value: str) -> str:
    """argparse ``type=``: a 0x-prefixed 20-byte hex address, else an error."""
    value = value.strip()
    if not ADDRESS_RE.match(value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a wallet address (0x followed by 40 hex digits)")
    return value


def output_name(address: str, suffix: str) -> str:
    """The file an importer writes for *address*: ``<address>_<suffix>.json``."""
    return f"{address.lower()}_{suffix}.json"
