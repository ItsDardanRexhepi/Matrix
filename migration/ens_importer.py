"""
ENS Importer — imports Ethereum Name Service records.

Resolves ENS names associated with an address and writes them as JSON
under imported/ens/ (--output changes it). Nothing is written into the
gateway's database.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import asyncio

from migration._onchain import FetchError, output_name, wallet_address

logger = logging.getLogger(__name__)

ENS_SUBGRAPH = "https://api.thegraph.com/subgraphs/name/ensdomains/ens"


async def fetch_ens_names(address: str) -> list[dict]:
    """Fetch ENS names owned by an address via The Graph.

    Raises FetchError when the subgraph refuses or cannot be reached, or
    answers with GraphQL errors (see migration/_onchain.py)."""
    import aiohttp

    query = """
    query($owner: String!) {
        domains(where: {owner: $owner}, first: 100) {
            name
            labelName
            createdAt
            expiryDate
            resolver {
                address
            }
            owner {
                id
            }
        }
    }
    """

    async with aiohttp.ClientSession() as session:
        try:
            async with session.post(
                ENS_SUBGRAPH,
                json={"query": query, "variables": {"owner": address.lower()}},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    raise FetchError(f"ENS subgraph answered HTTP {resp.status}")

                data = await resp.json()
        except FetchError:
            raise
        except Exception as e:
            raise FetchError(f"Failed to query ENS subgraph: {e}") from e

    if not isinstance(data, dict) or data.get("errors") or not isinstance(data.get("data"), dict):
        raise FetchError(f"ENS subgraph answered with errors: {str(data.get('errors') if isinstance(data, dict) else data)[:200]}")
    domains = data["data"].get("domains") or []

    records = []
    for domain in domains:
        records.append({
            "name": domain.get("name", ""),
            "label": domain.get("labelName", ""),
            "created_at": domain.get("createdAt", ""),
            "expiry_date": domain.get("expiryDate", ""),
            "resolver": (domain.get("resolver") or {}).get("address", ""),
            "owner": (domain.get("owner") or {}).get("id", ""),
        })

    return records


def main():
    parser = argparse.ArgumentParser(description=(
        "Look up the ENS names an address owns through The Graph's ENS subgraph "
        "and write them as a JSON file under imported/ens/ (--output changes the "
        "directory). Nothing is written into the gateway's database."))
    parser.add_argument("--address", required=True, type=wallet_address,
                        help="Ethereum address to look up ENS names for")
    parser.add_argument("--output", default="imported/ens",
                        help="Directory the JSON file is written to (default: imported/ens)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    try:
        records = asyncio.run(fetch_ens_names(args.address))
    except FetchError as e:
        logger.error("%s — nothing was written", e)
        sys.exit(1)

    if not records:
        logger.warning("No ENS names found for this address")
        sys.exit(0)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    output_file = output_dir / output_name(args.address, "ens")
    output_file.write_text(json.dumps(records, indent=2))

    logger.info(f"Imported {len(records)} ENS name(s)")


if __name__ == "__main__":
    main()
