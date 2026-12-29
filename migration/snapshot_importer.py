"""
Snapshot Importer — imports governance voting history from Snapshot.

Fetches voting records for an address from the Snapshot GraphQL API
and writes them as JSON under imported/snapshot/ (--output changes it).
Nothing is written into the gateway's database.
"""

import argparse
import json
import logging
import sys
from pathlib import Path

import asyncio

from migration._onchain import FetchError, output_name, wallet_address

logger = logging.getLogger(__name__)

SNAPSHOT_API = "https://hub.snapshot.org/graphql"


async def fetch_votes(address: str) -> list[dict]:
    """Fetch voting history for an address from Snapshot (the latest 1000).

    Raises FetchError when the API refuses or cannot be reached, or answers
    with GraphQL errors. A ranked-choice or approval vote (a list of choice
    numbers) is written as the list of the choices' names, and a weighted
    vote (choice number -> weight) as a name -> weight mapping; both used to
    be written as an empty choice."""
    import aiohttp

    query = """
    query($voter: String!) {
        votes(
            where: {voter: $voter},
            first: 1000,
            orderBy: "created",
            orderDirection: desc
        ) {
            id
            voter
            created
            choice
            space {
                id
                name
            }
            proposal {
                id
                title
                state
                choices
            }
        }
    }
    """

    async with aiohttp.ClientSession() as session:
        try:
            async with session.post(
                SNAPSHOT_API,
                json={"query": query, "variables": {"voter": address}},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    raise FetchError(f"Snapshot answered HTTP {resp.status}")

                data = await resp.json()
        except FetchError:
            raise
        except Exception as e:
            raise FetchError(f"Failed to query Snapshot: {e}") from e

    if not isinstance(data, dict) or data.get("errors") or not isinstance(data.get("data"), dict):
        raise FetchError(f"Snapshot answered with errors: {str(data.get('errors') if isinstance(data, dict) else data)[:200]}")
    votes = data["data"].get("votes") or []

    records = []
    for vote in votes:
        proposal = vote.get("proposal") or {}
        space = vote.get("space") or {}
        choices = proposal.get("choices", [])
        choice_value = vote.get("choice")

        def label(number):
            if isinstance(number, str) and number.isdigit():
                number = int(number)
            if isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= len(choices):
                return choices[number - 1]
            return str(number)

        choice_text = ""
        if isinstance(choice_value, bool):
            choice_text = str(choice_value)
        elif isinstance(choice_value, int):
            choice_text = label(choice_value)
        elif isinstance(choice_value, str):
            choice_text = choice_value
        elif isinstance(choice_value, list):
            choice_text = [label(n) for n in choice_value]
        elif isinstance(choice_value, dict):
            choice_text = {label(n): weight for n, weight in choice_value.items()}

        records.append({
            "vote_id": vote.get("id", ""),
            "space": space.get("name", space.get("id", "")),
            "proposal_title": proposal.get("title", ""),
            "proposal_state": proposal.get("state", ""),
            "choice": choice_text,
            "created": vote.get("created", 0),
        })

    return records


def main():
    parser = argparse.ArgumentParser(description=(
        "Fetch an address's votes from the Snapshot GraphQL API and write them "
        "as a JSON file under imported/snapshot/ (--output changes the "
        "directory). Nothing is written into the gateway's database."))
    parser.add_argument("--address", required=True, type=wallet_address,
                        help="Ethereum address to import votes for")
    parser.add_argument("--output", default="imported/snapshot",
                        help="Directory the JSON file is written to (default: imported/snapshot)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)

    try:
        records = asyncio.run(fetch_votes(args.address))
    except FetchError as e:
        logger.error("%s — nothing was written", e)
        sys.exit(1)

    if not records:
        logger.warning("No voting records found for this address")
        sys.exit(0)

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    output_file = output_dir / output_name(args.address, "votes")
    output_file.write_text(json.dumps(records, indent=2))

    logger.info(f"Imported {len(records)} vote(s)")


if __name__ == "__main__":
    main()
