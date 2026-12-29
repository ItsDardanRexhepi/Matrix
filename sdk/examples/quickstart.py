#!/usr/bin/env python3
"""
The Matrix SDK Quickstart — demonstrates basic usage of the MatrixClient.

Before running:
1. Start the Matrix gateway: python -m gateway.server
2. Run this script: python -m sdk.examples.quickstart

Steps 3 to 5 (Neo, /status and memory) take the gateway's operator key on a
gateway that has one set: the example passes MATRIX_API_KEY from the
environment as MatrixClient's api_key. Without it such a gateway refuses
them (403 for Neo, 401 for the others) and the example says so and stops.
"""

import asyncio
import os
import sys
sys.path.insert(0, ".")

from sdk import MatrixAPIError, MatrixClient


async def main():
    client = MatrixClient("http://localhost:18790", api_key=os.environ.get("MATRIX_API_KEY"))
    print(f"Connected: {client}")

    # 1. Health check
    print("\n── Health Check ──")
    try:
        health = await client.ahealth()
        print(f"Status: {health.status}")
        print(f"Agents: {health.agents}")
        print(f"Provider: {health.model_provider}")
    except Exception as e:
        print(f"Gateway not running: {e}")
        print("Start it with: python -m gateway.server")
        return

    # 2. Chat with Trinity
    print("\n── Chat with Trinity ──")
    response = await client.achat("Hello Trinity! What can you help me with?")
    print(f"Trinity: {response.text[:200]}")

    try:
        await operator_steps(client)
    except MatrixAPIError as e:
        print(f"Refused ({e.status}): set MATRIX_API_KEY to the gateway's operator key")
        return

    print("\nQuickstart complete!")


async def operator_steps(client: MatrixClient):
    # 3. Ask Neo to do something
    print("\n── Neo Execution ──")
    response = await client.achat("List the files in the current directory", agent="neo")
    print(f"Neo: {response.text[:200]}")
    if response.tool_calls:
        print(f"Tools used: {[tc.get('name') for tc in response.tool_calls]}")

    # 4. Platform status
    print("\n── Platform Status ──")
    status = await client.astatus()
    print(f"Version: {status.version}")
    print(f"Uptime: {status.uptime_seconds:.0f}s")
    print(f"Requests: {status.total_requests}")
    print(f"Sessions: {status.sessions}")

    # 5. Memory operations
    print("\n── Memory ──")
    await client.amemory_write("neo", "sdk_test", "quickstart completed")
    memory = await client.amemory_read("neo")
    print(f"Neo memory: {memory}")


if __name__ == "__main__":
    asyncio.run(main())
