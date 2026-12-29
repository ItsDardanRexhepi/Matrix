from __future__ import annotations

"""
Hivemind Orchestrator — coordinates the three agents of The Matrix.

Components:
- AgentOrchestrator: central coordinator for task assignment and tracking
- MessageBus: per-agent queues with file-backed persistence
- SharedContextLayer: thread-safe shared state with pub/sub
- TaskRouter: routes tasks based on agent capability
- AgentDelegate: handles cross-agent task delegation (Trinity -> Neo -> Trinity)
- EventBus: typed event-driven inter-agent communication
- LifecycleManager: session persistence, hooks, and state transitions

Architecture follows managed agent orchestration patterns:
- Neo acts as coordinator, delegating to Trinity (conversation) and Morpheus (guidance)
- All agent communication flows through typed events for auditability
- Sessions are persistent and resumable across context windows
- Lifecycle hooks enable governance without modifying agent logic

Extensible: adding a fourth agent requires one dict entry and one capability list.
"""

import asyncio
import json
import logging
import re
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Awaitable

from runtime.react_loop import ReActLoop, ReActContext, ReActResult, Message
from hivemind.events import EventBus, EventType, AgentEvent
from hivemind.lifecycle import LifecycleManager, HookPoint, SessionState, is_safe_session_id

logger = logging.getLogger(__name__)


# ─── Data Types ───────────────────────────────────────────────────────────────

class AgentRole(Enum):
    CONVERSATION = "conversation"
    EXECUTION = "execution"
    GUIDANCE = "guidance"


class TaskStatus(Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class AgentCapabilities:
    name: str
    role: AgentRole
    enabled: bool
    capabilities: list[str] = field(default_factory=list)
    system_prompt: str = ""


@dataclass
class Task:
    id: str
    type: str
    payload: dict
    source_agent: str
    target_agent: str
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    error: str = ""
    created_at: float = field(default_factory=time.time)
    completed_at: float | None = None


# ─── MessageBus ───────────────────────────────────────────────────────────────

class MessageBus:
    """Per-agent message queues with file-backed persistence.

    Each agent's file holds exactly the messages still waiting in its queue:
    ``send`` appends one, ``receive`` drops the one it hands out. A new bus over
    the same workspace therefore picks up what was sent and not yet received,
    and never hands out again a message that was already received. (The file
    used to keep every message ever sent until the next bus loaded it, so a
    restart redelivered messages that had been consumed.)
    """

    def __init__(self, workspace: str = "."):
        self.base_path = Path(workspace) / "hivemind" / "queues"
        self.base_path.mkdir(parents=True, exist_ok=True)
        self._queues: dict[str, asyncio.Queue] = {}
        # The serialized form of each pending message, in queue order: the
        # file's contents, kept so a receive can rewrite it without re-reading.
        self._pending_lines: dict[str, deque[str]] = {}

    def _queue_path(self, agent: str) -> Path:
        # The agent name becomes a file name, so it may not name a path.
        if not is_safe_session_id(agent):
            raise ValueError(f"invalid agent name for a message queue: {agent!r}")
        return self.base_path / f"{agent}.jsonl"

    def _get_queue(self, agent: str) -> asyncio.Queue:
        if agent not in self._queues:
            self._queue_path(agent)  # refuse a name that is not a file name
            self._queues[agent] = asyncio.Queue()
            self._pending_lines[agent] = deque()
            self._load_persisted(agent)
        return self._queues[agent]

    def _load_persisted(self, agent: str):
        """Load the messages still pending on disk into the in-memory queue."""
        path = self._queue_path(agent)
        if not path.exists():
            return
        try:
            lines = path.read_text().splitlines()
        except Exception as e:
            logger.error(f"Failed to load persisted messages for {agent}: {e}")
            return
        for line in lines:
            if not line.strip():
                continue
            try:
                msg = json.loads(line)
            except ValueError as e:
                # One damaged line costs that message, not the rest.
                logger.error(f"Skipping unreadable queued message for {agent}: {e}")
                continue
            self._queues[agent].put_nowait(msg)
            self._pending_lines[agent].append(line)
        self._rewrite(agent)

    def _rewrite(self, agent: str):
        """Make the agent's file hold exactly its pending messages."""
        lines = self._pending_lines[agent]
        try:
            self._queue_path(agent).write_text(
                "".join(line + "\n" for line in lines)
            )
        except Exception as e:
            logger.error(f"Failed to persist queue for {agent}: {e}")

    async def send(self, agent: str, message: dict):
        """Send a message to an agent's queue. Persists to disk."""
        queue = self._get_queue(agent)
        line = json.dumps(message, default=str)
        await queue.put(message)
        self._pending_lines[agent].append(line)
        try:
            with open(self._queue_path(agent), "a") as f:
                f.write(line + "\n")
        except Exception as e:
            logger.error(f"Failed to persist message for {agent}: {e}")

    async def receive(self, agent: str, timeout: float = 5.0) -> dict | None:
        """Receive a message from an agent's queue. Returns None on timeout.

        The received message leaves the agent's file too."""
        queue = self._get_queue(agent)
        try:
            message = await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        pending = self._pending_lines[agent]
        if pending:
            pending.popleft()
        self._rewrite(agent)
        return message

    def pending_count(self, agent: str) -> int:
        return self._get_queue(agent).qsize()


# ─── SharedContextLayer ──────────────────────────────────────────────────────

class SharedContextLayer:
    """Thread-safe shared state with pub/sub for cross-agent communication."""

    def __init__(self):
        self._state: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[Callable]] = {}

    def set(self, key: str, value: Any):
        with self._lock:
            self._state[key] = value
        self._notify(key, value)

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._state.get(key, default)

    def get_all(self) -> dict:
        with self._lock:
            return dict(self._state)

    def subscribe(self, key: str, callback: Callable):
        """Subscribe to changes on a specific key.

        Under the lock: "thread-safe" covered only the state, and two threads
        subscribing to one key could each create the list and lose a callback.
        """
        with self._lock:
            self._subscribers.setdefault(key, []).append(callback)

    def _notify(self, key: str, value: Any):
        # A snapshot taken under the lock, called OUTSIDE it: iterating the
        # live list raced subscribe(), and a callback that calls get()/set()
        # must not run while the non-reentrant lock is held.
        with self._lock:
            callbacks = list(self._subscribers.get(key, []))
        for callback in callbacks:
            try:
                callback(key, value)
            except Exception as e:
                logger.error(f"Subscriber error for {key}: {e}")


# ─── TaskRouter ──────────────────────────────────────────────────────────────

# Default capability mapping — extensible via config
AGENT_CAPABILITIES = {
    "neo": {
        "role": AgentRole.EXECUTION,
        "capabilities": [
            "bash", "execute", "blockchain", "deploy", "contract",
            "transfer", "tool", "web_search", "web_request", "file_ops",
            "attest", "nft", "defi", "stake", "payment", "compile",
        ],
    },
    "trinity": {
        "role": AgentRole.CONVERSATION,
        "capabilities": [
            "chat", "conversation", "explain", "help", "question",
            "translate", "summarize", "greet",
        ],
    },
    "morpheus": {
        "role": AgentRole.GUIDANCE,
        "capabilities": [
            "security", "risk", "warning", "irreversible", "guidance",
            "first_use", "pivotal", "explain_deep",
        ],
    },
}


def _mentions(text: str, keywords: list[str]) -> bool:
    """True when some keyword starts a word in ``text`` (case-insensitive).

    A keyword must begin at a word boundary but may run on, so "loans",
    "deploying" and "nfts" count while "undefined" (defi), "devote" (vote),
    "mistake" (stake) and "heartburn" (burn) do not. Plain substring matching
    sent those to Morpheus as first-use DeFi/DAOs or irreversible actions.
    """
    lowered = text.lower()
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(kw), lowered) for kw in keywords
    )


class TaskRouter:
    """Routes tasks to the correct agent based on capability matching."""

    def __init__(self, agents: dict[str, AgentCapabilities] | None = None):
        self._agents = agents or {}

    def route(self, task_type: str) -> str:
        """Determine which agent should handle a task type."""
        task_lower = task_type.lower()

        for agent_name, caps in AGENT_CAPABILITIES.items():
            if any(cap in task_lower for cap in caps["capabilities"]):
                return agent_name

        # Default to Neo for unknown task types (execution)
        return "neo"


# ─── AgentOrchestrator ───────────────────────────────────────────────────────

class HivemindOrchestrator:
    """
    Central coordinator that manages task assignment, tracks active tasks,
    handles task completion and failure, and coordinates agent handoffs.

    Uses managed agent orchestration:
    - EventBus for typed, auditable inter-agent communication
    - LifecycleManager for session persistence and hook-based governance
    - Neo as coordinator with single-level delegation to Trinity/Morpheus
    """

    def __init__(self, config: dict, react_loop: ReActLoop):
        self.config = config
        self.react_loop = react_loop
        workspace = config.get("workspace", ".")

        self.message_bus = MessageBus(workspace)
        self.shared_context = SharedContextLayer()
        self.task_router = TaskRouter()
        self.event_bus = EventBus(workspace)
        self.lifecycle = LifecycleManager(workspace)
        self.agents: dict[str, AgentCapabilities] = {}
        self.active_tasks: dict[str, Task] = {}
        self._user_firsts: dict[str, set[str]] = {}

        self._init_agents()
        self._init_event_handlers()

        # Subscribe to task completions so Trinity knows when Neo finishes
        self.shared_context.subscribe("task_completed", self._on_task_completed)

    def _init_agents(self):
        agents_config = self.config.get("agents", {})
        for name, caps_def in AGENT_CAPABILITIES.items():
            cfg = agents_config.get(name, {})
            self.agents[name] = AgentCapabilities(
                name=name,
                role=caps_def["role"],
                enabled=cfg.get("enabled", True),
                capabilities=caps_def["capabilities"],
                system_prompt=self.react_loop.get_agent_prompt(name),
            )

    def _init_event_handlers(self):
        """Register default event handlers for orchestration coordination."""
        # Log all task events
        self.event_bus.subscribe(
            EventType.TASK_COMPLETED, self._on_task_event,
        )
        self.event_bus.subscribe(
            EventType.TASK_FAILED, self._on_task_event,
        )
        # Track Morpheus interventions
        self.event_bus.subscribe(
            EventType.MORPHEUS_INTERVENTION, self._on_morpheus_event,
        )
        # Track security audit events
        self.event_bus.subscribe(
            EventType.AUDIT_BLOCKED, self._on_audit_blocked,
        )

    async def _on_task_event(self, event: AgentEvent):
        """Handle task lifecycle events."""
        logger.info(
            f"Task event: {event.type.value} from {event.source_agent} "
            f"-> {event.target_agent}: {event.payload.get('task_id', '?')}"
        )

    async def _on_morpheus_event(self, event: AgentEvent):
        """Track Morpheus interventions for analytics."""
        logger.info(
            f"Morpheus intervention: {event.payload.get('trigger', 'unknown')} "
            f"session={event.session_id}"
        )

    async def _on_audit_blocked(self, event: AgentEvent):
        """Handle blocked deployments from Glasswing audit."""
        logger.warning(
            f"Deployment BLOCKED by Glasswing audit: "
            f"{event.payload.get('reason', 'critical vulnerabilities')}"
        )

    def _on_task_completed(self, key: str, value: Any):
        """Callback when a task is completed — updates shared context."""
        logger.info(f"Task completed notification: {value}")

    # ─── Public API ────────────────────────────────────────────────────────

    async def handle_message(
        self,
        user_message: str,
        session_id: str,
        conversation: list[Message],
    ) -> dict:
        """
        Process a user message through the hivemind.
        Manages session lifecycle, emits events, checks Morpheus triggers,
        routes to Trinity, delegates to Neo if needed.
        """
        # Ensure session exists: in memory, else read back from disk (a
        # restart), else new. Starting a new one over a persisted session used
        # to overwrite its file and reset its counts.
        session = self.lifecycle.get_session(session_id)
        if not session:
            session = await self.lifecycle.resume_session(session_id)
            if session:
                await self.event_bus.emit(AgentEvent(
                    type=EventType.SESSION_RESUMED,
                    source_agent="orchestrator",
                    session_id=session_id,
                    payload={"agent": session.agent_name},
                ))
        if not session:
            session = await self.lifecycle.start_session(
                agent_name="trinity",
                session_id=session_id,
                metadata={"message_count": len(conversation)},
            )
            await self.event_bus.emit(AgentEvent(
                type=EventType.SESSION_STARTED,
                source_agent="orchestrator",
                session_id=session_id,
                payload={"agent": "trinity"},
            ))

        await self.lifecycle.record_message(session_id)

        # Check Morpheus triggers first
        morpheus_response = await self._check_morpheus_triggers(
            user_message, session_id, conversation,
        )
        if morpheus_response:
            await self.event_bus.emit(AgentEvent(
                type=EventType.MORPHEUS_INTERVENTION,
                source_agent="morpheus",
                target_agent="trinity",
                session_id=session_id,
                payload={"trigger": "pre_message", "message": user_message[:200]},
            ))
            self.lifecycle.mark_idle(session_id)
            return {
                "response": morpheus_response,
                "agent": "morpheus",
                "morpheus_triggered": True,
                "tool_calls": [],
            }

        # Route to Trinity for conversation
        context = ReActContext(
            agent_name="trinity",
            conversation=conversation + [Message(role="user", content=user_message)],
            system_prompt=self.agents["trinity"].system_prompt,
        )

        try:
            result = await self.react_loop.run(context)
        except Exception as e:
            # The session is not left ACTIVE with nothing recorded.
            await self.lifecycle.record_error(session_id, str(e)[:500])
            raise

        # Emit inter-agent message event
        await self.event_bus.emit(AgentEvent(
            type=EventType.MESSAGE_SENT,
            source_agent="trinity",
            target_agent="user",
            session_id=session_id,
            payload={"response_length": len(result.response)},
        ))

        self.lifecycle.mark_idle(session_id)

        return {
            "response": result.response,
            "agent": "trinity",
            "morpheus_triggered": False,
            "tool_calls": result.tool_calls,
        }

    async def delegate_task(
        self,
        task_type: str,
        payload: dict,
        source_agent: str = "trinity",
        session_id: str = "",
    ) -> Task:
        """
        Create a delegated task. Routes to the correct agent, executes it,
        and returns the result through the source agent.

        Emits TASK_DELEGATED, TASK_COMPLETED/TASK_FAILED events for
        observability and cross-agent coordination.
        """
        target_agent = self.task_router.route(task_type)
        task = Task(
            id=uuid.uuid4().hex[:12],
            type=task_type,
            payload=payload,
            source_agent=source_agent,
            target_agent=target_agent,
        )

        self.active_tasks[task.id] = task
        logger.info(f"Task {task.id}: {source_agent} -> {target_agent} ({task_type})")

        # Emit delegation event
        await self.event_bus.emit(AgentEvent(
            type=EventType.TASK_DELEGATED,
            source_agent=source_agent,
            target_agent=target_agent,
            session_id=session_id,
            payload={"task_id": task.id, "task_type": task_type},
        ))

        # A disabled agent is not run: handle_message already honours
        # agents.<name>.enabled for Morpheus, and delegation ran the agent
        # regardless. The task fails rather than going to another agent,
        # since e.g. a security check is not Neo's to run with tools.
        target = self.agents.get(target_agent)
        disabled = target is not None and not target.enabled

        # Send to target agent's queue (nothing is queued for a disabled agent)
        if not disabled:
            await self.message_bus.send(target_agent, {
                "task_id": task.id,
                "type": task_type,
                "payload": payload,
            })

        # Execute the task via the target agent's ReAct loop
        task.status = TaskStatus.IN_PROGRESS
        try:
            if disabled:
                raise RuntimeError(f"agent {target_agent} is disabled")
            result = await self.execute_operation(task_type, payload, target_agent)
            task.status = TaskStatus.COMPLETED
            task.result = result
            task.completed_at = time.time()

            # Update shared context so source agent knows
            self.shared_context.set("task_completed", {
                "task_id": task.id,
                "type": task_type,
                "result": str(result)[:500],
                "target_agent": target_agent,
            })

            # Emit completion event
            await self.event_bus.emit(AgentEvent(
                type=EventType.TASK_COMPLETED,
                source_agent=target_agent,
                target_agent=source_agent,
                session_id=session_id,
                payload={"task_id": task.id, "task_type": task_type},
            ))

        except Exception as e:
            task.status = TaskStatus.FAILED
            task.error = str(e)
            logger.error(f"Task {task.id} failed: {e}")

            # Emit failure event
            await self.event_bus.emit(AgentEvent(
                type=EventType.TASK_FAILED,
                source_agent=target_agent,
                target_agent=source_agent,
                session_id=session_id,
                payload={
                    "task_id": task.id,
                    "task_type": task_type,
                    "error": str(e)[:500],
                },
            ))

        return task

    async def execute_operation(
        self,
        operation: str,
        params: dict,
        agent: str = "neo",
    ) -> ReActResult:
        """Execute an operation via a specific agent's ReAct loop.

        The guidance agent (Morpheus) runs without tools here as it does when
        handle_message invokes it: it advises, it does not execute.
        """
        prompt = f"Execute this operation: {operation}\nParameters: {json.dumps(params, default=str)}"
        caps = self.agents.get(agent, AgentCapabilities("neo", AgentRole.EXECUTION, True))
        context = ReActContext(
            agent_name=agent,
            conversation=[Message(role="user", content=prompt)],
            system_prompt=caps.system_prompt,
            tools_enabled=caps.role != AgentRole.GUIDANCE,
        )
        return await self.react_loop.run(context)

    # ─── Morpheus Triggers ─────────────────────────────────────────────────

    async def _check_morpheus_triggers(
        self,
        user_message: str,
        session_id: str,
        conversation: list[Message],
    ) -> str | None:
        morpheus = self.agents.get("morpheus")
        if not morpheus or not morpheus.enabled:
            return None

        if self._is_on_demand_morpheus(user_message):
            return await self._invoke_morpheus(user_message, conversation)

        first_category = self._detect_first_use(user_message, session_id)
        if first_category:
            prompt = (
                f"The user is about to use {first_category} for the first time. "
                f"Explain what they are about to do before they do it. "
                f"Their message: {user_message}"
            )
            return await self._invoke_morpheus(prompt, conversation)

        if self._detect_irreversible(user_message):
            prompt = (
                f"The user is about to take an irreversible action. "
                f"State clearly what is about to happen and that it is permanent. "
                f"Their message: {user_message}"
            )
            return await self._invoke_morpheus(prompt, conversation)

        return None

    def _is_on_demand_morpheus(self, message: str) -> bool:
        triggers = ["explain", "what does this mean", "help me understand", "morpheus"]
        return _mentions(message, triggers)

    def _detect_first_use(self, message: str, session_id: str) -> str | None:
        categories = {
            "smart contracts": ["smart contract", "deploy contract", "solidity"],
            "DeFi": ["defi", "loan", "lending", "borrow", "yield", "liquidity"],
            "NFTs": ["nft", "mint nft", "create nft"],
            "DAOs": ["dao", "governance", "vote", "proposal"],
        }
        if session_id not in self._user_firsts:
            self._user_firsts[session_id] = set()
        for category, keywords in categories.items():
            if category in self._user_firsts[session_id]:
                continue
            if _mentions(message, keywords):
                self._user_firsts[session_id].add(category)
                return category
        return None

    def _detect_irreversible(self, message: str) -> bool:
        keywords = ["deploy", "execute contract", "transfer", "send eth", "send token", "burn", "swap", "stake"]
        return _mentions(message, keywords)

    async def _invoke_morpheus(self, prompt: str, conversation: list[Message]) -> str:
        context = ReActContext(
            agent_name="morpheus",
            conversation=conversation + [Message(role="user", content=prompt)],
            system_prompt=self.agents["morpheus"].system_prompt,
            tools_enabled=False,
        )
        return await self.react_loop.run_without_tools(context)
