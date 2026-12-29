from __future__ import annotations

"""
OpenSea Importer — imports NFT collection data from OpenSea.

Fetches NFT ownership records for a given address using the
OpenSea API and writes them as JSON under imported/opensea/ (--output
changes it). Nothing is written into the gateway's database.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import asyncio

from migration._onchain import FetchError, output_name, wallet_address

logger = logging.getLogger(__name__)

OPENSEA_API = "https://api.opensea.io/api/v2"


async def fetch_nfts(address: str, api_key: str | None = None) -> list[dict]:
    """Fetch NFTs owned by an address from OpenSea (up to 10 pages of 50).

    Raises FetchError when the API refuses or cannot be reached, on any page:
    the pages read before a failure are not returned as the address's NFTs."""
    import aiohttp

    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-API-KEY"] = api_key

    nfts = []
    next_cursor = None

    async with aiohttp.ClientSession() as session:
        for _ in range(10):  # max 10 pages
            params = {"owner": address, "limit": "50"}
            if next_cursor:
                params["next"] = next_cursor

            try:
                async with session.get(
                    f"{OPENSEA_API}/chain/ethereum/account/{address}/nfts",
                    headers=headers,
                    params=params,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    if resp.status == 401:
                        raise FetchError("OpenSea answered HTTP 401: an API key (--api-key) is required")
                    if resp.status != 200:
                        raise FetchError(f"OpenSea answered HTTP {resp.status}")

                    data = await resp.json()
            except FetchError:
                raise
            except Exception as e:
                raise FetchError(f"Failed to fetch from OpenSea: {e}") from e

            for nft in data.get("nfts", []):
                nfts.append({
                    "identifier": nft.get("identifier", ""),
                    "collection": nft.get("collection", ""),
                    "contract": nft.get("contract", ""),
                    "name": nft.get("name", ""),
                    "description": nft.get("description", ""),
                    "image_url": nft.get("image_url", ""),
                    "token_standard": nft.get("token_standard", ""),
                })

            next_cursor = data.get("next")
            if not next_cursor:
                break

    return nfts


def main():
    parser = argparse.ArgumentParser(description=(
        "Fetch the NFTs an address holds from the OpenSea API and write them as "
        "a JSON file under imported/opensea/ (--output changes the directory). "
        "Nothing is written into the gateway's database."))
    parser.add_argument("--address", required=True, type=wallet_address,
                        help="Ethereum address to import NFTs for")
    parser.add_argument("--api-key", default=None, help="OpenSea API key (optional)")
    parser.add_argument("--output", default="imported/opensea",
                        help="Directory the JSON file is written to (default: imported/opensea)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    try:
        nfts = asyncio.run(fetch_nfts(args.address, args.api_key))
    except FetchError as e:
        logger.error("%s — nothing was written", e)
        sys.exit(1)

    if not nfts:
        logger.warning("No NFTs found for this address")
        sys.exit(0)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    output_file = output_dir / output_name(args.address, "nfts")
    output_file.write_text(json.dumps(nfts, indent=2))

    logger.info(f"Imported {len(nfts)} NFT(s)")


if __name__ == "__main__":
    main()
