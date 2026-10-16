"""Wiring for ``--core v0``: the agent table, the v0 object graph, plug-ins from a directory.

Part of the composition root: the only place that builds agent adapters and hands them to the
v0 Core (invariant 6). ``build_agent`` picks the adapter (``fake``, ``claude-code``, ``openai``)
and wraps it for record/replay; ``wire_v0`` builds the registry, Ingestor, Commander and the
facade over the shared stores; ``load_plugin_dir`` reads a suite's plug-ins (``*.json`` with
``kind``/``name``/``registered_by``/``body``, and ``guide.md``) for registration at startup.
"""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma.core.calibration import Calibrator
from ppma.core.commander.commander import Commander
from ppma.core.commit import Committer
from ppma.core.expiry import ExpiryPolicy
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.core.v0 import EpistemicCoreV0
from ppma.core.views_v0 import ViewsV0
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.models.llm import LLMClient
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.harness import Harness
from ppma.runtime.ingress.router import V0Router
from ppma.storage.ports.read import EventLedgerReader, StateReader

logger = logging.getLogger(__name__)

AGENTS = ("fake", "claude-code", "openai")
"""The agents ``--agent`` can name; Codex and opencode are follow-ups (spec §13.2)."""

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
"""The model the headless Claude Code agent asks for unless ``--agent-model`` says otherwise."""

LIVE_AGENTS = frozenset({"claude-code", "openai"})


def is_live(agent: str, inference_mode: str) -> bool:
    """Whether model calls really happen (sizes the demo's timing knobs)."""
    return agent in LIVE_AGENTS and inference_mode != "replay"


def build_agent(
    kind: str,
    *,
    clock: Callable[[], datetime],
    model: str | None = None,
    client: LLMClient | None = None,
    cassette: CassetteStore | None = None,
    inference_mode: str = "builtin",
) -> Agent:
    """One agent per ``--agent`` kind, wrapped for record/replay when a cassette is given."""
    if kind not in AGENTS:
        raise ValueError(f"unknown agent {kind!r}; known: {', '.join(AGENTS)}")
    inner: Agent
    if kind == "fake":
        inner = FakeAgent(clock=clock)
    elif kind == "claude-code":
        inner = ClaudeCodeAgent(model=model or DEFAULT_CLAUDE_MODEL, clock=clock)
    else:
        if client is None:
            raise ValueError(
                "--agent openai needs PPMA_LLM_BASE_URL (an OpenAI-compatible endpoint)"
            )
        inner = OpenAIAgent(client, clock=clock)
    if cassette is not None:
        if inference_mode == "replay":
            return ReplayAgent(cassette, clock=clock)
        return ReplayAgent(cassette, inner=inner, clock=clock)
    # One routing table (spec §13.2): every task on the same agent until a second one is configured.
    return RoutingAgent({}, inner)


@dataclass(frozen=True, slots=True)
class WiredV0:
    """The v0 Core with its views, harness and router, ready for the Runtime."""

    core: EpistemicCoreV0
    views: ViewsV0
    harness: Harness
    router: V0Router


def wire_v0(
    committer: Committer,
    state: StateReader,
    ledger: EventLedgerReader,
    agent: Agent,
    *,
    calibrator: Calibrator,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
    horizon: Callable[[], datetime] | None = None,
    expiry: ExpiryPolicy | None = None,
    trim_threshold: int = DEFAULT_TRIM_THRESHOLD,
) -> WiredV0:
    """Build the v0 object graph over the shared stores (plan §9.2).

    ``trim_threshold`` is the facade's surface size limit (tests lower it to exercise the trim).
    """
    registry = PluginRegistry(state)
    policy = expiry or ExpiryPolicy()
    ingestor = Ingestor(state, agent, registry, clock=clock, ids=ids)
    commander = Commander(state, agent, registry, clock=clock, ids=ids, expiry=policy)
    core = EpistemicCoreV0(
        committer,
        state,
        ledger,
        ingestor,
        commander,
        registry,
        agent,
        calibrator=calibrator,
        expiry=policy,
        clock=clock,
        ids=ids,
        horizon=horizon,
        trim_threshold=trim_threshold,
    )
    return WiredV0(
        core=core,
        views=ViewsV0(state, registry),
        harness=AskHarness(agent, clock=clock),
        router=V0Router(core),
    )


@dataclass(frozen=True, slots=True)
class PluginFile:
    """One plug-in read from a directory: what ``register_plugin`` takes."""

    kind: str
    name: str
    body: dict[str, Any]
    registered_by: str


def load_plugin_dir(directory: Path) -> list[PluginFile]:
    """Read a suite's plug-ins: ``*.json`` files and an optional ``guide.md``.

    A JSON file holds ``{"kind": "category|verb|usage", "name": ..., "registered_by": <app>,
    "body": {...}}``; ``guide.md`` becomes the guide plug-in registered by ``config``.
    """
    if not directory.is_dir():
        raise ValueError(f"plug-in directory not found: {directory}")
    found: list[PluginFile] = []
    for path in sorted(directory.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"plug-in file {path} must hold one JSON object")
        try:
            found.append(
                PluginFile(
                    kind=str(raw["kind"]),
                    name=str(raw["name"]),
                    body=dict(raw["body"]),
                    registered_by=str(raw["registered_by"]),
                )
            )
        except KeyError as exc:
            raise ValueError(f"plug-in file {path} lacks {exc}") from exc
    guide = directory / "guide.md"
    if guide.is_file():
        found.append(
            PluginFile(
                kind="guide",
                name="guide",
                body={"text": guide.read_text(encoding="utf-8")},
                registered_by="config",
            )
        )
    return found


async def register_plugins(core: EpistemicCoreV0, plugins: list[PluginFile]) -> None:
    """Register every plug-in; a rejected one is logged and skipped (the Core keeps running)."""
    for plugin in plugins:
        try:
            await core.register_plugin(
                plugin.kind, plugin.name, plugin.body, registered_by=plugin.registered_by
            )
        except ValueError:
            logger.exception("plug-in %s/%s was rejected", plugin.kind, plugin.name)
