"""Wiring of the Epistemic Core v0: the agent table, the object graph, plug-ins from a directory.

Part of the composition root: the only place that builds agent adapters and hands them to the
v0 Core (invariant 6). ``build_agent`` picks the adapter (``fake``, ``claude-code``, ``openai``)
and wraps it for record/replay; ``wire_core`` builds the registry, Ingestor, Commander and the
facade over the shared stores; ``load_plugin_dir`` reads a suite's plug-ins (``*.json`` with
``kind``/``name``/``registered_by``/``body``, and ``guide.md``) for registration at startup.
"""

import json
import logging
import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import cast

from ppma.api.auth import OWNER_TOKEN_PATH
from ppma.bootstrap.trust import engine_trust
from ppma.core.calibration import Calibrator
from ppma.core.commander.commander import Commander
from ppma.core.commit import Committer
from ppma.core.expiry import ExpiryPolicy
from ppma.core.facade import EpistemicCore, PluginSeed
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.core.views import Views
from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import SANDBOX_ENV, SandboxUnavailable, sandboxed
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent, CliKind
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.harness import Harness
from ppma.hyper_agent.ports.trust import EngineTrust
from ppma.runtime.ingress.router import Router
from ppma.storage.ports.read import EventLedgerReader, StateReader

logger = logging.getLogger(__name__)

AGENTS = ("fake", "claude-code", "codex", "opencode", "openai")
"""The agents ``--agent`` can name; Codex and opencode are follow-ups (spec §13.2)."""

DEFAULT_CLAUDE_MODEL = "claude-sonnet-5-5"
"""The model the headless Claude Code agent asks for unless ``--agent-model`` says otherwise."""

LIVE_AGENTS = frozenset({"claude-code", "codex", "opencode", "openai"})


def is_live(agent: str, inference_mode: str) -> bool:
    """Whether model calls really happen (sizes the lanes' retry backoff)."""
    return agent in LIVE_AGENTS and inference_mode != "replay"


AGENT_HIDDEN_PATHS = (OWNER_TOKEN_PATH.expanduser().parent,)
"""What an agent's child process may not read: PPMA's config dir (the owner token, ADR-0030)."""


def check_agent_sandbox() -> None:
    """Run ``true`` inside the agent sandbox once, so a missing or unusable one fails at startup.

    An installed sandbox can still be unusable (no unprivileged user namespaces, a bubblewrap
    older than ``--disable-userns``); running it is the only real check. Raises ``ValueError``.
    Skipped when the owner turned the sandbox off (``PPMA_AGENT_SANDBOX=off``).
    """
    if os.environ.get(SANDBOX_ENV) == "off":
        return
    try:
        probe = sandboxed(("true",), AGENT_HIDDEN_PATHS, environ=os.environ)
    except SandboxUnavailable as exc:
        raise ValueError(f"--agent claude-code: {exc}") from exc
    try:
        ran = subprocess.run(probe, capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"--agent claude-code: the agent sandbox does not run: {exc}") from exc
    if ran.returncode != 0:
        detail = ran.stderr.decode("utf-8", "replace").strip()[:200] or f"exit {ran.returncode}"
        raise ValueError(
            f"--agent claude-code: the agent sandbox does not run on this host ({detail}); "
            "fix it or set PPMA_AGENT_SANDBOX=off"
        )


def build_agent(
    kind: str,
    *,
    clock: Callable[[], datetime],
    model: str | None = None,
    client: LLMClient | None = None,
    cassette: CassetteStore | None = None,
    inference_mode: str = "live",
    files: FileResolver | None = None,
    trust: EngineTrust | None = None,
) -> Agent:
    """One agent per ``--agent`` kind, wrapped for record/replay when a cassette is given.

    ``files`` reads the ``files://`` URIs of imported files (the data directory's file store).
    The engine sits behind the trust check (``trust``, else its kind's default level): a request
    it is not cleared for is refused before it is sent, recorded too (ADR-0033). Replay sends
    nothing, so it has no check.
    """
    if kind not in AGENTS:
        raise ValueError(f"unknown agent {kind!r}; known: {', '.join(AGENTS)}")
    if cassette is not None and inference_mode == "replay":
        # Replay never calls the agent, so none is built (no endpoint or CLI needed).
        return ReplayAgent(cassette, clock=clock)
    inner: Agent
    if kind == "fake":
        inner = FakeAgent(clock=clock)
    elif kind == "claude-code":
        check_agent_sandbox()
        inner = ClaudeCodeAgent(
            model=model or DEFAULT_CLAUDE_MODEL,
            clock=clock,
            hidden=AGENT_HIDDEN_PATHS,
            files=files,
        )
    elif kind in {"codex", "opencode"}:
        check_agent_sandbox()
        inner = CliAgent(
            cast(CliKind, kind), model=model, clock=clock, hidden=AGENT_HIDDEN_PATHS, files=files
        )
    else:
        if client is None:
            raise ValueError(
                "--agent openai needs PPMA_LLM_BASE_URL (an OpenAI-compatible endpoint)"
            )
        inner = OpenAIAgent(client, clock=clock, files=files)
    if trust is None:
        trust = engine_trust(kind, base_url=client.base_url if client is not None else None)
    inner = ClearedAgent(inner, trust)
    if cassette is not None:
        return ReplayAgent(cassette, inner=inner, clock=clock)
    # One routing table (spec §13.2): every task on the same agent until a second one is configured.
    return RoutingAgent({}, inner)


@dataclass(frozen=True, slots=True)
class WiredCore:
    """The Core with its views, harness and router, ready for the Runtime."""

    core: EpistemicCore
    views: Views
    harness: Harness
    router: Router


def wire_core(
    committer: Committer,
    state: StateReader,
    ledger: EventLedgerReader,
    agent: Agent,
    *,
    calibrator: Calibrator,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
    expiry: ExpiryPolicy | None = None,
    trim_threshold: int = DEFAULT_TRIM_THRESHOLD,
    plugins: Sequence[PluginSeed] = (),
) -> WiredCore:
    """Build the object graph over the shared stores (plan §9.2).

    ``trim_threshold`` is the facade's surface size limit (tests lower it to exercise the trim);
    ``plugins`` are the seeds the Core registers at every start (``--plugins``, the suite guide).
    """
    registry = PluginRegistry(state)
    policy = expiry or ExpiryPolicy()
    ingestor = Ingestor(state, agent, registry, clock=clock, ids=ids)
    commander = Commander(state, agent, registry, clock=clock, ids=ids, expiry=policy)
    core = EpistemicCore(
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
        trim_threshold=trim_threshold,
        plugins=plugins,
    )
    return WiredCore(
        core=core,
        views=Views(state, registry),
        harness=AskHarness(agent, clock=clock),
        router=Router(core),
    )


def load_plugin_dir(directory: Path) -> list[PluginSeed]:
    """Read a suite's plug-ins: ``*.json`` files and an optional ``guide.md``.

    A JSON file holds ``{"kind": "category|verb|usage", "name": ..., "registered_by": <app>,
    "body": {...}}``; ``guide.md`` becomes the guide plug-in registered by ``config``.
    """
    if not directory.is_dir():
        raise ValueError(f"plug-in directory not found: {directory}")
    found: list[PluginSeed] = []
    for path in sorted(directory.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"plug-in file {path} must hold one JSON object")
        try:
            found.append(
                PluginSeed(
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
            PluginSeed(
                kind="guide",
                name="guide",
                body={"text": guide.read_text(encoding="utf-8")},
                registered_by="config",
            )
        )
    return found
