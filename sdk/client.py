from __future__ import annotations

"""
MatrixClient — the main SDK client for interacting with The Matrix.

Provides sync and async methods for:
- Chat (single message and streaming)
- Memory operations (read/write)
- Blockchain operations (the capability catalog: 195 capabilities across 20 categories)
- Platform status and health checks
- Session management
"""

import asyncio
import concurrent.futures
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Iterator

logger = logging.getLogger(__name__)


class MatrixAPIError(Exception):
    """The gateway answered with a status other than 200.

    ``status`` is the HTTP status and ``body`` the response text. The message
    is ``"HTTP <status>: <body>"``, as the plain ``Exception`` this replaces
    carried, and it is still an ``Exception``, so ``except Exception`` keeps
    catching it."""

    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body}")
        self.status = status
        self.body = body


@dataclass
class ChatResponse:
    """Response from a chat request."""
    text: str
    agent: str
    tool_calls: list[dict] = field(default_factory=list)
    session_id: str = ""
    provider: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class HealthStatus:
    """Platform health status."""
    status: str
    agents: list[str]
    model_provider: str
    models: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


@dataclass
class PlatformStatus:
    """Full platform status."""
    version: str
    agents: list[str]
    sessions: int
    total_requests: int
    uptime_seconds: float
    memory_mb: float
    model: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


class MatrixClient:
    """
    Python SDK client for the Matrix platform.

    Example:
        client = MatrixClient("http://localhost:18790")

        # Chat with Trinity (the chat is public; no key needed)
        response = client.chat("Hello!")
        print(response.text)

        # Naming Neo takes the gateway's operator key, where one is set
        operator = MatrixClient("http://localhost:18790", api_key="YOUR_GATEWAY_KEY")
        response = operator.chat("What is the ETH/USD price?", agent="neo")
        print(response.tool_calls)

        # Check platform health
        health = client.health()
        print(health.status)

    ``api_key`` is the gateway's operator key (``gateway.api_key`` or
    ``MATRIX_API_KEY`` on the gateway). When it is given, every request
    carries it as ``Authorization: Bearer``; without it the client reaches the
    gateway's public routes, and a gateway with a key set answers the others
    401 and a chat naming Neo or Morpheus 403.
    """

    def __init__(self, base_url: str = "http://localhost:18790", session_id: str | None = None,
                 api_key: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self.api_key = api_key or ""
        self._async_session = None

    def _headers(self, extra: dict | None = None) -> dict:
        """The request headers: the operator key when one was given."""
        headers = dict(extra or {})
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    # ─── Sync API ──────────────────────────────────────────────────────────

    def chat(self, message: str, agent: str = "trinity", session_id: str | None = None) -> ChatResponse:
        """Send a chat message (synchronous)."""
        return self._run(self.achat(message, agent, session_id))

    def health(self) -> HealthStatus:
        """Check platform health (synchronous)."""
        return self._run(self.ahealth())

    def status(self) -> PlatformStatus:
        """Get full platform status (synchronous)."""
        return self._run(self.astatus())

    def memory_read(self, agent: str = "neo") -> dict:
        """Read agent memory (synchronous)."""
        return self._run(self.amemory_read(agent))

    def memory_write(self, agent: str, key: str, value: Any) -> bool:
        """Write to agent memory (synchronous)."""
        return self._run(self.amemory_write(agent, key, value))

    def blockchain(self, capability: str, **params) -> dict:
        """Execute a blockchain capability (synchronous)."""
        return self._run(self.ablockchain(capability, **params))

    # ─── Async API ─────────────────────────────────────────────────────────

    async def achat(self, message: str, agent: str = "trinity", session_id: str | None = None) -> ChatResponse:
        """Send a chat message (async)."""
        data = await self._post("/chat", {
            "message": message,
            "agent": agent,
            "session_id": session_id or self.session_id,
        })
        return ChatResponse(
            text=data.get("response", ""),
            agent=data.get("agent", agent),
            tool_calls=data.get("tool_calls", []),
            session_id=data.get("session_id", self.session_id),
            provider=data.get("provider", ""),
            raw=data,
        )

    async def ahealth(self) -> HealthStatus:
        """Check platform health (async)."""
        data = await self._get("/health")
        return HealthStatus(
            status=data.get("status", "unknown"),
            agents=data.get("agents", []),
            model_provider=data.get("model_provider", ""),
            models=data.get("models", {}),
            raw=data,
        )

    async def astatus(self) -> PlatformStatus:
        """Get full platform status (async)."""
        data = await self._get("/status")
        return PlatformStatus(
            version=data.get("version", ""),
            agents=data.get("agents", []),
            sessions=data.get("sessions", 0),
            total_requests=data.get("total_requests", 0),
            uptime_seconds=data.get("uptime_seconds", 0),
            memory_mb=data.get("memory_mb", 0),
            model=data.get("model", {}),
            raw=data,
        )

    async def amemory_read(self, agent: str = "neo") -> dict:
        """Read agent memory (async)."""
        data = await self._post("/memory/read", {"agent": agent})
        return data.get("memory", {})

    async def amemory_write(self, agent: str, key: str, value: Any) -> bool:
        """Write to agent memory (async)."""
        data = await self._post("/memory/write", {"agent": agent, "key": key, "value": value})
        return data.get("success", False)

    async def ablockchain(self, capability: str, **params) -> dict:
        """
        Execute a blockchain capability via Neo.

        Args:
            capability: Name of the blockchain capability (e.g., "smart_contract", "defi", "nft")
            **params: Parameters for the capability

        Returns:
            Result from the blockchain operation
        """
        message = f"Use the {capability} tool with these parameters: {json.dumps(params)}"
        response = await self.achat(message, agent="neo")
        return {
            "response": response.text,
            "tool_calls": response.tool_calls,
            "agent": response.agent,
        }

    async def astream_chat(self, message: str, agent: str = "trinity") -> AsyncIterator[str]:
        """Stream a chat response from ``POST /chat/stream`` (Server-Sent Events).

        Yields each ``token`` event's ``text`` payload as it arrives. Stops on
        the first ``done`` or ``error`` event. Falls back to a single
        :meth:`achat` call if the gateway returns a non-200 response.
        """
        import aiohttp

        body = {
            "message": message,
            "agent": agent,
            "session_id": self.session_id,
        }
        headers = self._headers({"Accept": "text/event-stream"})

        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.base_url}/chat/stream",
                json=body,
                headers=headers,
            ) as resp:
                if resp.status != 200:
                    # Streaming endpoint unavailable — fall back to /chat
                    response = await self.achat(message, agent)
                    yield response.text
                    return

                event_name = ""
                async for raw in resp.content:
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    if not line:
                        event_name = ""
                        continue
                    if line.startswith("event: "):
                        event_name = line[7:].strip()
                        continue
                    if line.startswith("data: "):
                        data_str = line[6:]
                        try:
                            data = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue
                        if event_name == "token":
                            text = data.get("text", "")
                            if text:
                                yield text
                        elif event_name == "done":
                            return
                        elif event_name == "error":
                            raise RuntimeError(data.get("error", "stream error"))

    # ─── Convenience Methods ───────────────────────────────────────────────

    async def convert_contract(
        self, source_code: str, source_lang: str = "pseudocode", **kwargs
    ) -> dict:
        """Convert a structured declaration into Solidity scaffolding.

        This is the real capability behind the contract surface. It returns the
        generated interface, state, and function signatures; deploying the
        result is a separate step you perform with your own tooling and signer.

        A conversion whose function bodies come back empty is reported as
        ``status: "partial"`` with an ``unimplemented`` list, and its audit
        block carries ``verdict: "not_applicable"`` rather than a pass — an
        empty contract has no vulnerabilities, which is not the same as safe.
        When a template is used (``template_used`` is set), ``generated_source``
        is that template (with the platform fee logic added when a fee recipient
        is configured), and the audit and ``unimplemented`` describe it: a
        function you declared that the template lacks is listed there. A
        function counts as implemented if it is written in that source, or if it
        is one of the externally callable functions the compiled template
        exposes, including public ones it inherits from OpenZeppelin (for erc721,
        e.g. ``balanceOf``, ``transferFrom``, ``royaltyInfo``). Inherited
        internal functions such as ``_safeMint`` do not count, so declaring one
        lists it as unimplemented. Matching is by function name only; the
        parameters you declared are not compared. On the template branch the
        contract name you wrote is used only if it can name that contract (a
        Solidity identifier that is not a keyword and not already declared by the
        template or its imports, e.g. not ``2026Drop`` or ``ERC721``); otherwise
        the contract is named ``ArtContract`` and ``contract_name_substituted``
        says what was replaced and why.
        """
        return await self.ablockchain(
            "contract_conversion",
            action="convert_contract",
            source_code=source_code,
            source_lang=source_lang,
            **kwargs,
        )

    async def deploy_contract(self, source_code: str, **kwargs) -> dict:
        """NOT IMPLEMENTED — deployment does not exist yet (RUN-2).

        This wrapper's old docstring promised a deployment with its gas paid
        by the platform. Nothing behind it deployed anything: the action routed to
        contract_conversion.convert, which generates Solidity and returns. The
        docstring was the most convincing part of the illusion, so it is the
        part that most needed correcting.

        Use :meth:`convert_contract` to generate Solidity. Deploying it is a
        separate step you perform with your own tooling and signer.
        """
        raise NotImplementedError(
            "Contract deployment is not implemented. The gateway returns HTTP 501 "
            "for /api/v1/contracts/deploy. Use convert_contract() to generate "
            "Solidity, then deploy it with your own tooling and signer."
        )

    async def send_payment(self, to: str, amount: str, token: str = "ETH") -> dict:
        """Ask Neo to send ETH with his `payment` tool, or with his `stablecoin` tool a stablecoin it lists for the network, from the platform wallet. Gas is paid by the platform within its sponsorship policy."""
        if token == "ETH":
            return await self.ablockchain("payment", action="send_eth", to=to, amount=amount)
        return await self.ablockchain("stablecoin", action="transfer", token=token, to=to, amount=amount)

    async def mint_nft(self, contract_address: str, to: str, token_uri: str = "") -> dict:
        """Mint an NFT. Gas is paid by the platform within its sponsorship policy."""
        return await self.ablockchain("nft", action="mint", contract_address=contract_address, to=to, token_uri=token_uri)

    async def get_price(self, pair: str = "ETH/USD") -> dict:
        """Get price from Chainlink oracle."""
        return await self.ablockchain("oracle", action="get_price", pair=pair)

    async def create_attestation(self, action: str, agent: str = "neo", **details) -> dict:
        """Ask for an EAS attestation — which the platform refuses.

        The platform's key signs no attestation a request composes: the ``eas``
        tool this asks Neo to use refuses ``attest``, and the reply says so.
        The platform records an action on-chain itself, when it executes it.
        Kept so a caller that uses this name is told that, not handed an
        AttributeError."""
        return await self.ablockchain("eas", action="attest", data={"action": action, "agent": agent, **details})

    async def averify_iap(self, signed_transaction: str) -> dict:
        """Report a StoreKit-signed transaction JWS to POST /api/v1/iap/verify.

        The server verifies the full x5c chain to Apple's pinned root and
        records the transaction (subscriptions and the consumable). Fail-closed
        server-side: unconfigured -> 503, any verification failure -> 401, a
        purchase another account already holds -> 409 (each raised here).

        Note: there is deliberately NO SDK method for /api/v1/iap/asn — that is
        the App Store Server Notifications webhook, called by Apple's servers,
        never by a client.
        """
        return await self._post("/api/v1/iap/verify",
                                {"signedTransaction": signed_transaction})

    def verify_iap(self, signed_transaction: str) -> dict:
        """Sync wrapper for :meth:`averify_iap`."""
        return self._run(self.averify_iap(signed_transaction))

    # ─── Session Management ────────────────────────────────────────────────

    def new_session(self) -> str:
        """Start a new conversation session."""
        self.session_id = uuid.uuid4().hex[:12]
        return self.session_id

    # ─── Internal ──────────────────────────────────────────────────────────

    async def _get(self, path: str) -> dict:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{self.base_url}{path}", headers=self._headers()) as resp:
                if resp.status != 200:
                    raise MatrixAPIError(resp.status, await resp.text())
                return await resp.json()

    async def _post(self, path: str, data: dict) -> dict:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.base_url}{path}",
                json=data,
                headers=self._headers({"Content-Type": "application/json"}),
            ) as resp:
                if resp.status != 200:
                    raise MatrixAPIError(resp.status, await resp.text())
                return await resp.json()

    def _run(self, coro):
        """Run an async coroutine synchronously and return its result.

        Called where an event loop is already running (a Jupyter notebook, an
        async application), the coroutine runs on a loop of its own in another
        thread and this call waits for it. It used to hand the loop's
        ``run_in_executor`` future back instead, so ``client.chat(...)`` in a
        notebook returned an ``asyncio.Future``, not a ``ChatResponse``, and a
        failure surfaced nowhere."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coro)
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()

    def __repr__(self):
        return f"MatrixClient(base_url='{self.base_url}', session_id='{self.session_id}')"
