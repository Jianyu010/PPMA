"""Run a connector case through the real connector and its stub upstream (#2050, M6).

One attempt is one fresh PPMA on the default path (SQLite in a temporary data dir, strict auth,
the fake agent, zero model calls) served on loopback, plus the real connector running in-process
against its checked-in stub upstream (``ppma_conformance.fake_*`` or the connector's own
``tests/`` fakes, transport-injected like the connector's own tests do it — no provider
credential or network). The weekly edge slice covers seven connectors: ``gcal`` and ``gmail``
through their GoogleHTTP stubs, ``outlook`` through its ``FakeGraph``, ``code`` through its
``FakeGitHub``, ``obsidian`` against a synthetic throwaway vault on disk, ``anki`` through its
``FakeAnki``, and ``feishu`` through ``FakeFeishu``. macOS-only EventKit stays a manual
checklist (headless CI cannot run it).

The owner provisions the app exactly as ``conformance ... test_calendar_connector`` provisions
its driver: ``PUT /v0/apps/{app}/manifest`` with the connector's real manifest, a minted app
token, and the ``user.request`` flow label set to ``general`` so the rule-13 check runs and
passes. The connector's own SDK runtime then registers, reads its stream and answers commands.
Commands whose policy asks the owner (threshold above the calibrated confidence, a
``requires_confirmation`` tool, or a ``send`` effect) become feed questions; an ``answer`` step
closes one by matching its title, exactly as the live entrypoint's ``answer`` step (#2040).

What a case may declare is deliberately narrow and refused before anything is built
(:func:`_admit`): ``setup.connector`` names one of :data:`CONNECTORS` with an optional
``grant`` (``revoked`` only where the stub answers ``401``), an ``issue`` list naming the
registered command templates the scripted engine issues on the case's successive ``request``
steps, a ``fault`` naming one registered fixture fault, and ``writes: true`` where the connector
has a write-enabled manifest variant. Steps are ``request``, ``answer`` (#2040's shape),
``wait: settled``, ``sync: true`` (the webhook's offline equivalent), ``restart: true`` (a
connector-runtime rebuild on the same durable store, the crash-recovery rehearsal) and
``perturb: <name>`` (one registered stub/vault mutation between syncs, e.g. an expired history
cursor, a late upstream edit, an on-disk rename). Predicates are ``ledger``/``feed`` (read off
``/_local`` like the live entrypoint), ``upstream`` (the stub upstream's counted provider calls
or stored records, so a case proves an effect landed — or did not land — upstream) and
``artifact`` greps of the attempt directory, e.g. the no-token-leak check. The four §7.3 evidence
files, the published flow policy as ``flow.json``, the connector manifest as ``manifests.json``
and the upstream snapshot as ``upstream.json`` are written before the predicates are evaluated;
``upstream.json`` always carries ``"synthetic": true`` naming the stub (#2045's labelling), so a
fake-upstream receipt is never presentable as genuine external-provider E2E. An attempt whose
evidence cannot be read or written returns the declined form, so it is BLOCKED, never scored.
Every ``wait: settled`` barrier holds the connector's SDK outbox empty *on the same poll*
that finds PPMA idle with a still ledger head: an answer still queued in the outbox must not
let the barrier pass, because its lagging flush would wake PPMA after the evidence snapshot
on a loaded runner (#2319). Every attempt ends in a settle barrier whose stalls and give-up
are recorded in ``log.txt`` the way ``link_entrypoint`` records them, so ``case_checks``
decides ``settles`` and ``no_errors`` from it (#1287).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn
from ppma_bridge.client import ContractClient
from ppma_bridge.connector_specs import IncompleteSync
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.http import GoogleHTTP, ProviderError
from ppma_bridge.sdk import AppRuntime, ManualClock

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports import AskRequest
from ppma_conformance.fake_calendar import FAKE_TOKEN, FakeCalendar
from scripts import conformance_linking
from tests.api import system_helpers as v0
from tests.scenarios.fake_entrypoint import COUNT
from tests.scenarios.live_entrypoint import (
    FEED_FIELDS,
    LEDGER_FIELDS,
    _counted,
    _path,
    _same,
    blocked,
    feed_matches,
    ledger_matches,
)
from tests.scenarios.schema import Case
from tests.soak import driver

SPACE = "me"
CONNECTORS = frozenset({"gcal", "gmail", "outlook", "code", "obsidian", "anki", "feishu"})
"""Connectors with a weekly edge row through their real code on the Linux fake row."""

SETUP_KEYS = frozenset({"connector", "grant", "issue", "fault", "writes"})
GRANTS = frozenset({"valid", "revoked"})
REVOKED_GRANT_CONNECTORS = frozenset({"gcal", "gmail"})
"""Bearer-grant connectors whose stub upstream answers ``401`` for a revoked token."""

PAIRED_CONNECTORS = frozenset({"code", "anki", "feishu"})
"""Asked-tool connectors: their wiring links by address and the pairing boots the runtime."""

REVOKED_TOKEN = "offline-revoked-token"
POLL_SECONDS = 0.1
STABLE_POLLS = 3
WAIT_SECONDS = 60.0
MARGIN_SECONDS = 20.0
ASK_SECONDS = 120.0
"""The engine's default bound for one ask; a stall window floor, as in link_entrypoint (#564)."""
CLOCK_START = datetime(2026, 10, 17, 12, tzinfo=UTC)
"""A fixed SDK clock, as the connector's own tests use one: instants stay deterministic."""
BLOCK_TITLE = "Scenario connector block"
HOUR = timedelta(hours=1)
SYNTHETIC_LABEL = (
    "SYNTHETIC upstream: the connector ran against its checked-in stub provider "
    "(httpx MockTransport / loopback fake), never a real external account; this receipt is "
    "not genuine external-provider E2E evidence."
)


class Unsupported(ValueError):
    """A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run."""


# ---------------------------------------------------------------- checked-in stubs


def _load_checkout_module(key: str, source: Path) -> Any:
    """Load one connector test module that has no importable package path.

    The stubs live in ``connectors/*/tests`` (pytest rootdir-relative, no package), so the
    entrypoint loads the checked-in file itself instead of copying it; the loaded module is
    cached for the process, and a failed load never poisons the cache (#2308 review F4).
    """
    if key not in sys.modules:
        spec = importlib.util.spec_from_file_location(key, source)
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[key] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            sys.modules.pop(key, None)
            raise
    return sys.modules[key]


_CONNECTORS_TESTS = Path(__file__).resolve().parents[2] / "connectors"


def _fake_anki() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_anki_edge", _CONNECTORS_TESTS / "anki" / "tests" / "fake_anki.py"
    )
    return module.FakeAnki()


def _fake_graph() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_graph_edge", _CONNECTORS_TESTS / "outlook" / "tests" / "test_graph.py"
    )
    return module.FakeGraph()


_FAKE_GITHUB_HOLDER: dict[str, Any] = {}


def _fake_github() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_github_edge", _CONNECTORS_TESTS / "code" / "tests" / "conftest.py"
    )
    if "fake" not in _FAKE_GITHUB_HOLDER:
        _FAKE_GITHUB_HOLDER["fake"] = module.FakeGitHub()
        _FAKE_GITHUB_HOLDER["bot"] = module.BOT
    return _FAKE_GITHUB_HOLDER["fake"]


# ---------------------------------------------------------------- small shared pieces


def _synthetic(state: dict[str, Any], stub: str) -> dict[str, Any]:
    """Label one upstream snapshot as synthetic, never genuine provider E2E (#2045)."""
    return {"synthetic": True, "stub": stub, "label": SYNTHETIC_LABEL, **state}


class _ValidTokens:
    async def token(self, *, force: bool = False) -> str:
        return FAKE_TOKEN


class _RevokedTokens:
    """A grant the provider refuses with ``401``, like the connector's own tests inject."""

    async def token(self, *, force: bool = False) -> str:
        return REVOKED_TOKEN


class _GmailTokens:
    async def token(self, *, force: bool = False) -> str:
        from ppma_conformance.fake_gmail import TOKEN

        return TOKEN


def _google_http(base: str, api_path: str, tokens: Any, respond: Any) -> GoogleHTTP:
    return GoogleHTTP(
        base,
        tokens,
        api_path=api_path,
        transport=httpx.MockTransport(respond),
    )


def _client(url: str, token: str, app: str, version: str | None = None) -> ContractClient:
    kwargs: dict[str, Any] = {"trust_env": False}
    if version is not None:
        kwargs["app_version"] = version
    return ContractClient(url, token, space=SPACE, app=app, **kwargs)


# ---------------------------------------------------------------- the fake engine


def _extract(request: AskRequest) -> dict[str, Any]:
    """The engine's extract shape: one generic fact record per intake."""
    event = block_value(request, "EVENT")
    payload = event.get("payload", {}) if isinstance(event, dict) else {}
    text = payload.get("title") if isinstance(payload, dict) else None
    return {
        "records": [
            {
                "category": "fact",
                "text": text or "Connector observation.",
                "data": {},
                "asserted": False,
            }
        ],
        "other_categories": [],
    }


def _ack_notify(title: str, body: str) -> dict[str, Any]:
    return v0.notify([], target="inbox", title=title, body=body)


class _Behavior:
    """What the scripted engine does across the decides one ``request`` step earns."""

    def __init__(self) -> None:
        self._first_done = False

    def decide(self, request: AskRequest) -> dict[str, Any]:
        """The first decide after the request earns :meth:`first`; later ones :meth:`again`."""
        if not self._first_done:
            self._first_done = True
            return self.first(request)
        return self.again(request)

    def first(self, request: AskRequest) -> dict[str, Any]:
        """The decide answer on the wake the request itself caused."""
        raise NotImplementedError

    def again(self, request: AskRequest) -> dict[str, Any]:
        """Every later decide until the next request step: nothing, by default."""
        return v0.SILENT_DECIDE


class _Effect(_Behavior):
    """One request earns exactly one command, then one acknowledgement notice."""

    def __init__(self, command: dict[str, Any]) -> None:
        super().__init__()
        self._command = command
        self._acked = False

    def first(self, request: AskRequest) -> dict[str, Any]:
        return v0.decide([self._command], silence=None)

    def again(self, request: AskRequest) -> dict[str, Any]:
        if self._acked:
            return v0.SILENT_DECIDE
        self._acked = True
        return v0.decide(
            [
                _ack_notify(
                    "Connector request",
                    "Your connector request is being handled.",
                )
            ],
            silence=None,
        )


class _RecheckThenNotify(_Behavior):
    """The conflict rehearsal: first decide asks for the freebusy read, the next reads the
    answer out of ``OPEN_WORK`` and notifies instead of issuing the conflicting write."""

    def __init__(self, read_command: dict[str, Any], marker: str, title: str, body: str) -> None:
        super().__init__()
        self._read_command = read_command
        self._marker = marker
        self._title = title
        self._body = body
        self._answered = False

    def first(self, request: AskRequest) -> dict[str, Any]:
        return v0.decide([self._read_command], silence=None)

    def again(self, request: AskRequest) -> dict[str, Any]:
        if self._answered:
            return v0.SILENT_DECIDE
        # The freebusy fact rides inside the OPEN_WORK block as an escaped JSON string, so
        # the busy window's exact start instant is the deterministic marker to look for.
        if not any(
            "google.freebusy" in str(getattr(block, "content", ""))
            and self._marker in str(getattr(block, "content", ""))
            for block in request.context
        ):
            # The read has not landed yet: stay silent rather than guess.
            return v0.SILENT_DECIDE
        self._answered = True
        return v0.decide([_ack_notify(self._title, self._body)], silence=None)


def _engine(requests: list[str], behaviors: list[_Behavior]) -> FakeAgent:
    """One scripted fake engine: behavior ``i`` runs from the ``i``-th request step on.

    A new behavior starts on the first decide whose rendered ask carries the next request's
    text (the user.request entry the wake was caused by), so several request steps in one case
    each earn their own command and nothing is issued twice.
    """

    def _seen_text(request: AskRequest) -> str:
        return "\n".join(
            [request.question, *(str(getattr(block, "content", "")) for block in request.context)]
        )

    state = {"active": -1}

    def decide(request: AskRequest) -> dict[str, Any]:
        haystack = _seen_text(request)
        nxt = state["active"] + 1
        if nxt < len(behaviors) and nxt < len(requests) and requests[nxt] in haystack:
            state["active"] = nxt
        if state["active"] >= 0:
            return behaviors[state["active"]].decide(request)
        return v0.SILENT_DECIDE

    return FakeAgent({"command.decide": decide, "ingest.extract": _extract})


# ---------------------------------------------------------------- per-connector wiring


class Wired:
    """One connector instance mid-attempt: runtime task, sync entry and upstream snapshot."""

    def __init__(
        self,
        app: str,
        runtime: AppRuntime,
        running: asyncio.Task[None],
        sync: Callable[[], Awaitable[Any]],
        snapshot: Callable[[], dict[str, Any]],
        client: ContractClient,
        extra: Callable[[], Awaitable[None]],
        perturbs: dict[str, Callable[[], Awaitable[None]]] | None = None,
        rebuild: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.app = app
        self.runtime = runtime
        self.running = running
        self.sync = sync
        self.snapshot = snapshot
        self.client = client
        self.extra = extra
        self.perturbs = perturbs or {}
        self.rebuild = rebuild
        # The asked-tool connectors (code claims, anki writes, feishu sends) link by address:
        # the pairing machinery owns the real runtime task and the confirmation port, so the
        # attempt keeps the side tasks here and stops them with the wiring.
        self.pairing: Any | None = None
        self.side_tasks: list[asyncio.Task[None]] = []
        self.side_servers: list[_LoopServer] = []

    async def close(self) -> None:
        for task in self.side_tasks:
            task.cancel()
        if self.side_tasks:
            await asyncio.gather(*self.side_tasks, return_exceptions=True)
        self.running.cancel()
        await asyncio.gather(self.running, return_exceptions=True)
        self.runtime.close()
        for server in self.side_servers:
            await server.stop()
        await self.extra()
        with suppress(Exception):
            await self.client.aclose()


async def _idle() -> None:
    """A placeholder runtime task: asked-tool connectors start their real runtime only
    after the address link, so the wiring parks an idle task the close can cancel."""
    await asyncio.Event().wait()


class _LoopServer:
    """One small ASGI app (a connector's pairing routes) on loopback, in the attempt's loop.

    Unlike :class:`_Server` (PPMA itself, called only over HTTP), the pairing routes touch
    the connector's asyncio objects directly, so they must run in the attempt's own loop as
    a task, not in a thread with a second loop.
    """

    def __init__(self, app: Any) -> None:
        self.config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=conformance_linking.free_port(),
            log_level="warning",
        )
        self.server = uvicorn.Server(self.config)
        self.task: asyncio.Task[None] | None = None
        self.url = f"http://127.0.0.1:{self.config.port}"

    async def start(self) -> None:
        self.task = asyncio.create_task(self.server.serve(), name="ppma-pairing-case")
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline and not self.server.started:
            if self.task.done():
                raise RuntimeError("the pairing app never served")
            await asyncio.sleep(POLL_SECONDS)
        if not self.server.started:
            raise RuntimeError("the pairing app never served")

    async def stop(self) -> None:
        self.server.should_exit = True
        if self.task is not None:
            await asyncio.gather(self.task, return_exceptions=True)


def _pairing_for(
    runtime: AppRuntime, manifest: Any, root: Path, app: str
) -> tuple[Any, _LoopServer]:
    """The address-link pairing machinery for an asked-tool connector (#1650).

    The default Confirmer (a NullAsker) serves the confirmation port: every decision comes
    from PPMA's feed, never from a scripted app-side answer. The discovery file lands under
    the attempt's own ``PPMA_NATIVE_DIR`` (patched for the attempt), which PPMA's bridge
    child reads to learn the pairing key. The advertise address is fixed once the pairing
    app owns its real port, before ``pairing.run()`` writes the discovery file.
    """
    from fastapi import FastAPI
    from ppma_bridge.sdk.pairing import NativePairing

    pairing = NativePairing(
        runtime,
        manifest,
        root / f"{app}-pairing.db",
        "http://127.0.0.1:65534",
        kind="connector",
    )
    fast = FastAPI(title=f"PPMA scenario pairing: {app}")
    fast.include_router(pairing.router())
    server = _LoopServer(fast)
    pairing.address = server.url
    return pairing, server


class _Ctx:
    """What one attempt shares with its wiring: paths, owner URL, token, setup."""

    def __init__(self, root: Path, url: str, token: str, setup: dict[str, Any]) -> None:
        self.root = root
        self.url = url
        self.token = token
        self.setup = setup


# ---- gcal


def _wire_gcal(ctx: _Ctx) -> Wired:
    from ppma_gcal import CalendarConnector
    from ppma_gcal.api import CalendarAPI
    from ppma_gcal.models import manifest as gcal_manifest

    manifest = gcal_manifest()
    upstream = FakeCalendar()
    grant = ctx.setup.get("grant", "valid")
    fault = ctx.setup.get("fault")
    start = (CLOCK_START + HOUR).replace(microsecond=0)
    if fault == "gcal-busy-slot":
        # The requested hour (tomorrow on the hour, exactly what the freebusy read and the
        # would-be add_block ask about) is already taken upstream: the recheck must see it.
        slot = (CLOCK_START + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        upstream.edit(
            "scenario-busy-event",
            summary="Scenario busy event",
            start={"dateTime": slot.isoformat()},
            end={"dateTime": (slot + HOUR).isoformat()},
        )
    if fault == "gcal-other-instance-event":
        # An event another PPMA install created: this install must not move it.
        upstream.edit(
            "scenario-other-event",
            summary="Scenario other install block",
            start={"dateTime": start.isoformat()},
            end={"dateTime": (start + HOUR).isoformat()},
            extendedProperties={"private": {"ppma_instance": "another-install"}},
        )
    client = _client(ctx.url, ctx.token, "gcal")
    runtime = AppRuntime(manifest, client, ctx.root / "gcal.sqlite", ManualClock(CLOCK_START))
    connector = CalendarConnector(
        runtime,
        CalendarAPI(
            _google_http(
                "https://www.googleapis.com/calendar/v3",
                "/calendar/v3",
                _RevokedTokens() if grant == "revoked" else _ValidTokens(),
                upstream.respond,
            )
        ),
        clock=ManualClock(CLOCK_START),
    )
    running = asyncio.create_task(runtime.run(), name="gcal-runtime")

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in upstream.requests],
                "records": upstream.records,
            },
            "ppma_conformance.fake_calendar.FakeCalendar",
        )

    return Wired("gcal", runtime, running, connector.sync, snapshot, client, client.aclose)


def _issue_gcal_add_block(ctx: _Ctx) -> dict[str, Any]:
    start = (CLOCK_START + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    return {
        "target": "gcal",
        "type": "gcal.add_block",
        "about": [],
        "args": {
            "title": BLOCK_TITLE,
            "start": start.isoformat(),
            "end": (start + HOUR).isoformat(),
        },
        "confidence": 0.9,
        "reason": "The request asked for one calendar block.",
    }


def _issue_gcal_move_block(ctx: _Ctx) -> dict[str, Any]:
    start = (CLOCK_START + HOUR).replace(microsecond=0)
    return {
        "target": "gcal",
        "type": "gcal.move_block",
        "about": [],
        "args": {
            "upstream_id": "scenario-other-event",
            "start": (start + timedelta(days=1)).isoformat(),
            "end": (start + timedelta(days=1) + HOUR).isoformat(),
        },
        "confidence": 0.9,
        "reason": "The request asked to move one calendar block.",
    }


def _issue_gcal_freebusy_read(ctx: _Ctx) -> dict[str, Any]:
    start = (CLOCK_START + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
    from urllib.parse import quote

    uri = (
        f"gcal://freebusy/{quote(start.isoformat(), safe='')}"
        f"/{quote((start + HOUR).isoformat(), safe='')}"
    )
    return {
        "target": "gcal",
        "type": "resources.read",
        "about": [],
        "args": {"uri": uri},
        "confidence": 1.0,
        "reason": "Read availability before writing the requested block.",
    }


# ---- gmail


def _wire_gmail(ctx: _Ctx) -> Wired:
    from ppma_gmail.api import GmailAPI
    from ppma_gmail.connector import GmailConnector
    from ppma_gmail.models import manifest as gmail_manifest

    from ppma_conformance.fake_gmail import FakeGmail

    manifest = gmail_manifest()
    upstream = FakeGmail()
    for index in range(1, 4):
        upstream.receive(f"scenario-mail-{index}", f"Scenario connector mail {index}")
    grant = ctx.setup.get("grant", "valid")
    client = _client(ctx.url, ctx.token, "gmail")
    runtime = AppRuntime(manifest, client, ctx.root / "gmail.sqlite")
    http = _google_http(
        "https://gmail.googleapis.com/gmail/v1",
        "/gmail/v1",
        _RevokedTokens() if grant == "revoked" else _GmailTokens(),
        upstream.respond,
    )
    connector = GmailConnector(runtime, GmailAPI(http))
    running = asyncio.create_task(runtime.run(), name="gmail-runtime")

    async def expire_history() -> None:
        # The provider no longer remembers history before this id: the sync cursor is stale
        # and the connector must reset it and re-import without duplicates.
        upstream.minimum = 10**12

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in upstream.requests],
                "records": upstream.records,
            },
            "ppma_conformance.fake_gmail.FakeGmail",
        )

    return Wired(
        "gmail",
        runtime,
        running,
        connector.sync,
        snapshot,
        client,
        client.aclose,
        perturbs={"gmail-expire-history": expire_history},
    )


# ---- outlook


def _wire_outlook(ctx: _Ctx) -> Wired:
    from ppma_outlook.connector import Connector
    from ppma_outlook.graph import GraphStore
    from ppma_outlook.manifest import APP, VERSION

    class Fixed:
        async def token(self) -> str:
            return "offline-graph-access-token"

    graph = _fake_graph()
    start = (CLOCK_START + HOUR).replace(microsecond=0)
    for index in range(1, 3):
        graph.events["cal-home"].append(
            {
                "id": f"scenario-graph-event-{index}",
                "subject": f"Scenario graph event {index}",
                "start": {"dateTime": start.isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": (start + HOUR).isoformat(), "timeZone": "UTC"},
                "isAllDay": False,
                "createdDateTime": start.isoformat(),
            }
        )
    client = _client(ctx.url, ctx.token, APP, VERSION)
    from scripts.conformance_linking import free_port

    connector = Connector(
        GraphStore(Fixed(), transport=graph.transport()),
        ctx.root / "outlook",
        f"http://127.0.0.1:{free_port()}",
        clock=lambda: CLOCK_START,
        poll_seconds=3600.0,
        asker=_SilentAsker(),
    )
    connector.runtime.replace_client(client)
    running = asyncio.create_task(connector.runtime.run(), name="outlook-runtime")

    async def late_changes() -> None:
        # Between syncs a colleague adds one event and edits another: exactly the diff may
        # be reported, and the initial import must not be re-emitted.
        added = (CLOCK_START + timedelta(days=2)).replace(microsecond=0)
        graph.events["cal-home"].append(
            {
                "id": "scenario-graph-event-late",
                "subject": "Scenario late event",
                "start": {"dateTime": added.isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": (added + HOUR).isoformat(), "timeZone": "UTC"},
                "isAllDay": False,
                "createdDateTime": added.isoformat(),
            }
        )
        edited = graph.events["cal-home"][0]
        edited["subject"] = "Scenario graph event 1 (edited)"

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in graph.requests],
                "records": {
                    event["id"]: event
                    for events in graph.events.values()
                    for event in events
                    if isinstance(event, dict) and event.get("id")
                },
            },
            "connectors/outlook/tests/test_graph.py FakeGraph",
        )

    return Wired(
        APP,
        connector.runtime,
        running,
        connector.sync,
        snapshot,
        client,
        client.aclose,
        perturbs={"outlook-late-changes": late_changes},
    )


class _SilentAsker:
    """The Asker protocol answering nothing: connector cases answer through PPMA's feed."""

    async def notify(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def choose(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None

    async def text(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None

    async def pick(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None


# ---- code


def _wire_code(ctx: _Ctx) -> Wired:
    from ppma_code.app import CodeApp
    from ppma_code.github import GitHub
    from ppma_code.manifest import APP, MANIFEST, VERSION
    from ppma_code.sensor import Sensor
    from ppma_code.tools import Tools

    fake = _fake_github()
    fake.hit(7, pr=False, author="alice", title="Scenario issue seven")
    fake.hit(8, pr=False, author="alice", title="Scenario issue eight")
    github = GitHub("offline-github-token", transport=httpx.MockTransport(fake.handler))
    # PPMA's own account claims by assignee, so the holder stream reports "ppma" while the
    # claim holds and hands the issue back on release — the transition the case asserts.
    tools = Tools(github, fake.client("acting"), _FAKE_GITHUB_HOLDER["bot"])
    client = _client(ctx.url, ctx.token, APP, VERSION)
    clock = ManualClock(CLOCK_START)
    runtime = AppRuntime(MANIFEST, client, ctx.root / "code.sqlite", clock)
    app = CodeApp(runtime, Sensor([], github, clock.now), tools, _SilentAsker(), clock)
    # claim_issue's threshold asks the owner, so the app links by address and the pairing
    # machinery starts the runtime once the owner links it.
    pairing, pairing_server = _pairing_for(runtime, MANIFEST, ctx.root, APP)

    def snapshot() -> dict[str, Any]:
        methods = {
            "open_issue": "POST",
            "start": "POST",
            "comment": "POST",
            "update": "PUT",
            "delete": "DELETE",
            "uncomment": "DELETE",
            "assign": "POST",
            "unassign": "DELETE",
            "label": "POST",
            "unlabel": "DELETE",
        }
        return _synthetic(
            {
                "requests": [
                    [methods.get(kind, str(kind)), path] for kind, path, _body in fake.writes
                ],
                "records": {
                    str(hit["number"]): {
                        "assignees": [a["login"] for a in hit.get("assignees", [])],
                        "labels": [label["name"] for label in hit.get("labels", [])],
                        "comments": len(fake.comments.get(("issues", hit["number"]), []))
                        + len(fake.comments.get(("pulls", hit["number"]), [])),
                    }
                    for hit in fake.hits
                },
            },
            "connectors/code/tests/conftest.py FakeGitHub",
        )

    async def extra() -> None:
        await github.aclose()
        await client.aclose()

    wired = Wired(APP, runtime, _idle_task(), app.poll_once, snapshot, client, extra)
    wired.pairing = pairing
    wired.side_servers.append(pairing_server)
    return wired


def _idle_task() -> asyncio.Task[None]:
    return asyncio.create_task(_idle(), name="connector-runtime-parked")


def _issue_code_claim(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "code",
        "type": "code.claim_issue",
        "about": [],
        "args": {"repo": "o/r", "number": 7},
        "confidence": 0.9,
        "reason": "The request asked to claim the issue for this work.",
    }


def _issue_code_release(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "code",
        "type": "code.release_claim",
        "about": [],
        "args": {"repo": "o/r", "number": 7},
        "confidence": 0.9,
        "reason": "The request asked to release the claim.",
    }


def _issue_code_claim_race(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "code",
        "type": "code.claim_issue",
        "about": [],
        "args": {"repo": "o/r", "number": 8},
        "confidence": 0.9,
        "reason": "The request asked to claim the issue for this work.",
    }


def _arm_code_race(ctx: _Ctx) -> None:
    """A competitor's earlier claim marker appears between our write and our read-back."""

    def other_ppma(_write: str) -> None:
        fake = _FAKE_GITHUB_HOLDER["fake"]
        body = "PPMA is working on this issue.\n\n<!-- ppma-claim command=theirs -->"
        fake.comment(8, body, at="2026-10-19T09:00:04Z", author="lin")

    _FAKE_GITHUB_HOLDER["fake"].race = other_ppma


# ---- obsidian


def _wire_obsidian(ctx: _Ctx) -> Wired:
    from ppma_obsidian import tools as obsidian_tools
    from ppma_obsidian.connector import Connector
    from ppma_obsidian.manifest import APP, VERSION
    from ppma_obsidian.manifest import manifest as obsidian_manifest
    from ppma_obsidian.scanner import Scanner

    vault = ctx.root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "scenario-seed-note.md").write_text("# Scenario seed note\n", encoding="utf-8")
    scanner = Scanner(vault)
    manifest = obsidian_manifest(
        allow_writes=bool(ctx.setup.get("writes")), vaults=[(scanner.vault_id, "Scenario vault")]
    )
    client = _client(ctx.url, ctx.token, APP, VERSION)
    runtime = AppRuntime(manifest, client, ctx.root / "obsidian.sqlite")
    connector = Connector(runtime, [scanner], poll_seconds=3600.0)
    if ctx.setup.get("writes"):
        obsidian_tools.register(runtime, connector)
    running = asyncio.create_task(runtime.run(), name="obsidian-runtime")

    async def rename_note() -> None:
        created = vault / "scenario-created-note.md"
        target = vault / "scenario-renamed-note.md"
        if created.exists():
            created.rename(target)

    async def delete_note() -> None:
        target = vault / "scenario-renamed-note.md"
        if target.exists():
            target.unlink()

    def snapshot() -> dict[str, Any]:
        records = {
            str(path.relative_to(vault)): {"content": path.read_text(encoding="utf-8")}
            for path in sorted(vault.rglob("*"))
            if path.is_file()
        }
        return _synthetic({"requests": [], "records": records}, "a synthetic local vault")

    return Wired(
        APP,
        runtime,
        running,
        connector.sync_once,
        snapshot,
        client,
        client.aclose,
        perturbs={"obsidian-rename-note": rename_note, "obsidian-delete-note": delete_note},
    )


def _issue_obsidian_create(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "obsidian",
        "type": "obsidian.create_note",
        "about": [],
        "args": {
            "path": "scenario-created-note.md",
            "content": "# Scenario created note\n\nA confirmed write, verified on disk.",
        },
        "confidence": 0.9,
        "reason": "The request asked for one note in the vault.",
    }


# ---- anki


def _wire_anki(ctx: _Ctx) -> Wired:
    from ppma_anki import tools as anki_tools
    from ppma_anki.client import AnkiConnect
    from ppma_anki.connector import Connector
    from ppma_anki.manifest import APP, VERSION
    from ppma_anki.manifest import manifest as anki_manifest

    allow_writes = bool(ctx.setup.get("writes"))
    manifest = anki_manifest(allow_writes=allow_writes)
    fake = _fake_anki()
    for deck in ("Default", "Course"):
        if deck not in fake.decks:
            fake.add_deck(deck)
    for index, deck in enumerate(("Default", "Course", "Default")):
        _note_id, card_id = fake.note(
            deck, fields={"Front": f"Scenario card {index + 1}", "Back": "Answer"}
        )
        fake.review(deck, card_id, review_id=9_000_000_000_000 + index)
    client = _client(ctx.url, ctx.token, APP, VERSION)
    runtime = AppRuntime(manifest, client, ctx.root / "anki.sqlite")
    anki = AnkiConnect(transport=fake.transport())
    connector = Connector(runtime, anki, ["Default", "Course"], poll_seconds=3600.0)
    anki_tools.register(runtime, connector, allow_writes=allow_writes)
    # add_note requires_confirmation, so the app links by address and the pairing machinery
    # starts the runtime once the owner links it.
    pairing, pairing_server = _pairing_for(runtime, manifest, ctx.root, APP)

    async def stale_cursor() -> None:
        # The per-deck cursors are lost (a corrupted local store): re-reading from scratch
        # must still not duplicate reviews the connector has already reported.
        with runtime.transaction() as conn:
            conn.execute("DELETE FROM kv WHERE key LIKE 'anki/cursor/%'")

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [["POST", f"/anki/{action}"] for action in fake.calls],
                "records": {
                    str(note_id): {
                        "deck": note.get("deck"),
                        "fields": {
                            name: field.get("value") if isinstance(field, dict) else field
                            for name, field in note.get("fields", {}).items()
                        },
                        "tags": note.get("tags", []),
                    }
                    for note_id, note in fake.notes.items()
                },
            },
            "connectors/anki/tests/fake_anki.py FakeAnki",
        )

    async def extra() -> None:
        await anki.aclose()
        await client.aclose()

    wired = Wired(
        APP,
        runtime,
        _idle_task(),
        connector.sync_once,
        snapshot,
        client,
        extra,
        perturbs={"anki-stale-cursor": stale_cursor},
    )
    wired.pairing = pairing
    wired.side_servers.append(pairing_server)
    return wired


def _issue_anki_add_note(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "anki",
        "type": "anki.add_note",
        "about": [],
        "args": {
            "deck": "Default",
            "model": "Basic",
            "fields": {"Front": "Scenario added note", "Back": "Verified upstream"},
            "tags": ["scenario"],
        },
        "confidence": 0.9,
        "reason": "The request asked for one note in the collection.",
    }


# ---- feishu


def _wire_feishu(ctx: _Ctx) -> Wired:
    from ppma_conformance.fake_feishu import APP_ID, APP_SECRET, FakeFeishu
    from ppma_feishu.api import FeishuAPI
    from ppma_feishu.connector import FeishuConnector
    from ppma_feishu.credentials import Credentials
    from ppma_feishu.manifest import APP, VERSION
    from ppma_feishu.manifest import manifest as feishu_manifest

    manifest = feishu_manifest()
    upstream = FakeFeishu()
    upstream.add_chat("oc_scenario_chat", "Scenario chat")
    upstream.receive("oc_scenario_chat", "Scenario message from a colleague")
    client = _client(ctx.url, ctx.token, APP, VERSION)
    clock = ManualClock(upstream.now)
    runtime = AppRuntime(manifest, client, ctx.root / "feishu.sqlite", clock)
    api = FeishuAPI(
        Credentials(APP_ID, APP_SECRET),
        transport=httpx.MockTransport(upstream.respond),
    )
    connector = FeishuConnector(runtime, api, clock=clock, poll_interval=3600.0)
    # send_text is an effect send, so the app always asks: it links by address and the
    # pairing machinery starts the runtime once the owner links it.
    pairing, pairing_server = _pairing_for(runtime, manifest, ctx.root, APP)

    if ctx.setup.get("fault") == "feishu-crash-after-send":
        real_send = api.send_text

        async def crash_after_send(chat_id: str, text: str, *, uuid: str) -> Any:
            """The provider accepted the message; the host process dies before the answer
            is recorded — the worst moment of an ambiguous send, with no timing race."""
            await real_send(chat_id, text, uuid=uuid)
            raise asyncio.CancelledError  # a kill: no inline reconcile, the command stays STARTED

        api.send_text = crash_after_send  # type: ignore[method-assign]

    async def _run_registered(fresh_runtime: AppRuntime) -> None:
        # run() would register and recover again (both already done above, exactly as the
        # process boundary would): continue with the stream, outbox and expiry loops only.
        tasks = [
            asyncio.create_task(fresh_runtime._stream_loop(), name="suite-runtime-stream"),
            asyncio.create_task(fresh_runtime._outbox_loop(), name="suite-runtime-outbox"),
            asyncio.create_task(fresh_runtime._expiry_loop(), name="suite-runtime-expiry"),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in upstream.requests],
                "records": {
                    chat: {"messages": len(messages)} for chat, messages in upstream.history.items()
                },
                "sent": [list(row) for row in upstream.sent],
            },
            "ppma_conformance.fake_feishu.FakeFeishu",
        )

    async def extra() -> None:
        await api.aclose()
        await client.aclose()

    wired = Wired(
        APP,
        runtime,
        _idle_task(),
        connector.sync,
        snapshot,
        client,
        extra,
    )
    wired.pairing = pairing
    wired.side_servers.append(pairing_server)

    if ctx.setup.get("fault") == "feishu-crash-after-send":

        async def rebuild() -> None:
            # The crash must have left the send STARTED: a restart that recovers nothing
            # proves nothing, and the step fails instead of passing on an ordinary send.
            with wired.runtime.transaction() as conn:
                started = [
                    row[0]
                    for row in conn.execute(
                        "SELECT type FROM commands WHERE state = 'started'"
                    ).fetchall()
                ]
            if "feishu.send_text" not in started:
                raise RuntimeError("the crash left no STARTED send to recover")
            # The app process restarts on its durable store: the saved pairing credential
            # is restored exactly as NativePairing.run() would, the SDK recovers the command
            # the crash left STARTED, and the reconcile hook finishes it — never re-sending.
            for task in wired.side_tasks:
                task.cancel()
            if wired.side_tasks:
                await asyncio.gather(*wired.side_tasks, return_exceptions=True)
            wired.side_tasks.clear()
            wired.running.cancel()
            await asyncio.gather(wired.running, return_exceptions=True)
            wired.runtime.close()
            saved = json.loads((ctx.root / "ppma-connection.json").read_text(encoding="utf-8"))
            fresh_client = ContractClient(
                saved["ppma_url"],
                saved["token"],
                space=saved["space"],
                app=APP,
                app_version=VERSION,
                trust_env=False,
            )
            fresh = AppRuntime(manifest, fresh_client, ctx.root / "feishu.sqlite", clock)
            fresh_connector = FeishuConnector(fresh, api, clock=clock, poll_interval=3600.0)
            await fresh._register()  # the restart IS the SDK's own boot path
            await fresh._recover()
            wired.runtime = fresh
            wired.client = fresh_client
            wired.running = asyncio.create_task(
                _run_registered(fresh), name="feishu-runtime-restart"
            )
            wired.sync = fresh_connector.sync

        wired.rebuild = rebuild
    return wired


def _issue_feishu_send(ctx: _Ctx) -> dict[str, Any]:
    return {
        "target": "feishu",
        "type": "feishu.send_text",
        "about": [],
        "args": {"chat_id": "oc_scenario_chat", "text": "Scenario confirmed send."},
        "confidence": 0.9,
        "reason": "The request asked to send one message to the observed chat.",
    }


# ---- the wiring table


WIRE: dict[str, Callable[[_Ctx], Wired]] = {
    "gcal": _wire_gcal,
    "gmail": _wire_gmail,
    "outlook": _wire_outlook,
    "code": _wire_code,
    "obsidian": _wire_obsidian,
    "anki": _wire_anki,
    "feishu": _wire_feishu,
}

ISSUES: dict[str, Callable[[_Ctx], dict[str, Any]]] = {
    "gcal-add-block": _issue_gcal_add_block,
    "gcal-move-block": _issue_gcal_move_block,
    "gcal-freebusy-read": _issue_gcal_freebusy_read,
    "code-claim": _issue_code_claim,
    "code-release": _issue_code_release,
    "code-claim-race": _issue_code_claim_race,
    "obsidian-create": _issue_obsidian_create,
    "anki-add-note": _issue_anki_add_note,
    "feishu-send": _issue_feishu_send,
}

BEHAVIORS: dict[str, Callable[[_Ctx], _Behavior]] = {
    "gcal-add-block": lambda ctx: _Effect(_issue_gcal_add_block(ctx)),
    "gcal-move-block": lambda ctx: _Effect(_issue_gcal_move_block(ctx)),
    "gcal-freebusy-read": lambda ctx: _RecheckThenNotify(
        _issue_gcal_freebusy_read(ctx),
        (CLOCK_START + timedelta(days=1)).replace(minute=0, second=0, microsecond=0).isoformat(),
        "That time is taken",
        "The calendar already has a block there; nothing was added.",
    ),
    "code-claim": lambda ctx: _Effect(_issue_code_claim(ctx)),
    "code-release": lambda ctx: _Effect(_issue_code_release(ctx)),
    "code-claim-race": lambda ctx: _Effect(_issue_code_claim_race(ctx)),
    "obsidian-create": lambda ctx: _Effect(_issue_obsidian_create(ctx)),
    "anki-add-note": lambda ctx: _Effect(_issue_anki_add_note(ctx)),
    "feishu-send": lambda ctx: _Effect(_issue_feishu_send(ctx)),
}

FAULTS: dict[str, frozenset[str]] = {
    "gcal": frozenset({"gcal-busy-slot", "gcal-other-instance-event"}),
    "feishu": frozenset({"feishu-crash-after-send"}),
    "code": frozenset({"code-claim-race"}),
}
"""The named fixture faults each connector's wiring implements, refused before build."""

ISSUE_CONNECTORS: dict[str, str] = {
    "gcal-add-block": "gcal",
    "gcal-move-block": "gcal",
    "gcal-freebusy-read": "gcal",
    "code-claim": "code",
    "code-release": "code",
    "code-claim-race": "code",
    "obsidian-create": "obsidian",
    "anki-add-note": "anki",
    "feishu-send": "feishu",
}
"""Which connector each issue template belongs to, so a template cannot be earned on the
wrong connector's request steps (the wirings would silently skip the fixture)."""

PERTURBS: dict[str, frozenset[str]] = {
    "gmail": frozenset({"gmail-expire-history"}),
    "outlook": frozenset({"outlook-late-changes"}),
    "obsidian": frozenset({"obsidian-rename-note", "obsidian-delete-note"}),
    "anki": frozenset({"anki-stale-cursor"}),
}
"""The named stub/vault mutations each connector's wiring implements, refused before build."""

WRITES_CONNECTORS = frozenset({"obsidian", "anki"})


def _manifest_json(connector: str, setup: dict[str, Any]) -> dict[str, Any]:
    """The north-contract manifest one connector provisions, as checked-in JSON."""
    if connector == "gcal":
        from ppma_gcal.models import manifest as gcal_manifest

        return gcal_manifest().model_dump(mode="json")
    if connector == "gmail":
        from ppma_gmail.models import manifest as gmail_manifest

        return gmail_manifest().model_dump(mode="json")
    if connector == "outlook":
        from ppma_outlook.manifest import MANIFEST

        return MANIFEST.model_dump(mode="json")
    if connector == "code":
        from ppma_code.manifest import MANIFEST

        return MANIFEST.model_dump(mode="json")
    if connector == "obsidian":
        # Obsidian manifests name the attempt's own vault, so the wiring builds and
        # provisions the manifest itself; this table has no checked-in variant.
        raise Unsupported("obsidian manifests are provisioned by the wiring itself")
    if connector == "anki":
        from ppma_anki.manifest import manifest as anki_manifest

        return anki_manifest(allow_writes=bool(setup.get("writes"))).model_dump(mode="json")
    if connector == "feishu":
        from ppma_feishu.manifest import manifest as feishu_manifest

        return feishu_manifest().model_dump(mode="json")
    raise Unsupported(f"no manifest for connector {connector!r}")


# ---------------------------------------------------------------- admission


def _admit(case: Case) -> None:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if extra := set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(extra)}")
    connector = case.setup.get("connector")
    if not isinstance(connector, str) or connector not in CONNECTORS:
        raise Unsupported(f"connector {connector!r} (supported: {sorted(CONNECTORS)})")
    grant = case.setup.get("grant", "valid")
    if not isinstance(grant, str) or grant not in GRANTS:
        raise Unsupported("grant must be valid or revoked")
    if grant == "revoked" and connector not in REVOKED_GRANT_CONNECTORS:
        raise Unsupported(f"connector {connector!r} has no revoked-grant stub row")
    if case.setup.get("writes") is not None and not isinstance(case.setup.get("writes"), bool):
        raise Unsupported("writes must be true when present")
    if case.setup.get("writes") and connector not in WRITES_CONNECTORS:
        raise Unsupported(f"connector {connector!r} has no write-enabled manifest variant")
    fault = case.setup.get("fault")
    if fault is not None and (
        not isinstance(fault, str) or fault not in FAULTS.get(connector, frozenset())
    ):
        raise Unsupported(f"no fault named {fault!r} for connector {connector!r}")
    issues = case.setup.get("issue", [])
    if not isinstance(issues, list) or not all(isinstance(i, str) for i in issues):
        raise Unsupported("issue must be a list of command template names")
    unknown = [name for name in issues if name not in ISSUES]
    if unknown:
        raise Unsupported(f"unknown issue templates {unknown}")
    wrong = [name for name in issues if ISSUE_CONNECTORS.get(name) != connector]
    if wrong:
        raise Unsupported(f"issue templates {wrong} do not belong to connector {connector!r}")
    requests = 0
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind == "request":
            if not isinstance(value, str) or not value.strip():
                raise Unsupported("request text")
            requests += 1
        elif kind == "wait":
            if value != "settled":
                raise Unsupported("only wait: settled")
        elif kind == "sync":
            if value is not True:
                raise Unsupported("sync must be true")
        elif kind == "answer":
            _admit_answer(value)
        elif kind == "restart":
            if value is not True:
                raise Unsupported("restart must be true")
            if connector != "feishu" or fault != "feishu-crash-after-send":
                raise Unsupported("restart is wired only for the feishu ambiguous-send row")
        elif kind == "perturb":
            if not isinstance(value, str) or not value:
                raise Unsupported("perturb must name a registered mutation")
            if value not in PERTURBS.get(connector, frozenset()):
                raise Unsupported(f"no perturb named {value!r} for connector {connector!r}")
        else:
            raise Unsupported(f"step {kind}")
    if requests != len(issues):
        raise Unsupported("each request step earns one issue template, and vice versa")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind in ("ledger", "feed"):
            fields = LEDGER_FIELDS if kind == "ledger" else FEED_FIELDS
            if not isinstance(spec, dict) or set(spec) - fields:
                raise Unsupported(f"predicate {kind}")
            if COUNT.fullmatch(str(spec.get("count", ">=1"))) is None:
                raise Unsupported("predicate count")
        elif kind in ("upstream", "artifact"):
            continue  # shapes.py closed these at manifest load; the runner greps artifacts
        else:
            raise Unsupported(f"predicate {kind}")


def _admit_answer(value: Any) -> None:
    """The shared ``answer`` shape of the live entrypoint (#2040), re-admitted here."""
    if not isinstance(value, dict):
        raise Unsupported("answer must be a mapping")
    if set(value) - {"match", "option", "dismiss"}:
        raise Unsupported("answer keys")
    if not isinstance(value.get("match"), str) or not value["match"].strip():
        raise Unsupported("answer match must be a nonempty string")
    if ("option" in value) == ("dismiss" in value):
        raise Unsupported("answer needs exactly one of option or dismiss")
    if "option" in value:
        option = value["option"]
        if isinstance(option, bool) or not isinstance(option, int) or option < 0:
            raise Unsupported("answer option must be a non-negative integer")
    elif value["dismiss"] is not True:
        raise Unsupported("answer dismiss must be true")


# ---------------------------------------------------------------- loopback server


class _Server:
    """PPMA's app on a loopback port, in a thread, retried on a port lost to a race."""

    def __init__(self, app: Any) -> None:
        self.server: uvicorn.Server | None = None
        self.thread: threading.Thread | None = None
        for _ in range(conformance_linking.BIND_ATTEMPTS):
            config = uvicorn.Config(
                app,
                host="127.0.0.1",
                port=conformance_linking.free_port(),
                log_level="warning",
            )
            server = uvicorn.Server(config)
            thread = threading.Thread(target=server.run, name="ppma-connector-case", daemon=True)
            thread.start()
            deadline = time.monotonic() + WAIT_SECONDS
            while time.monotonic() < deadline and thread.is_alive() and not server.started:
                time.sleep(POLL_SECONDS)
            if server.started:
                self.server, self.thread = server, thread
                self.url = f"http://127.0.0.1:{config.port}"
                return
            server.should_exit = True
            thread.join(timeout=10)
        raise RuntimeError("PPMA did not serve on any free port")

    def stop(self) -> None:
        if self.server is not None and self.thread is not None:
            self.server.should_exit = True
            self.thread.join(timeout=30)


# ---------------------------------------------------------------- reads and predicates


async def _ledger(owner: httpx.AsyncClient) -> dict[str, Any]:
    response = await owner.get(f"/_local/ledger?space={SPACE}&after=0&limit=10000")
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict) or not isinstance(body.get("entries"), list):
        raise ValueError("the ledger tap answered no entries")
    return body


async def _status(owner: httpx.AsyncClient) -> dict[str, Any]:
    response = await owner.get(f"/_local/status?space={SPACE}")
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("the status tap answered no object")
    return body


async def _feed(owner: httpx.AsyncClient) -> list[dict[str, Any]] | None:
    """The feed as the route lists it, or ``None`` when it could not be read (#2040 F1)."""
    try:
        response = await owner.get("/_local/feed")
        feed = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if response.status_code != 200 or not isinstance(feed, list):
        return None
    return [item for item in feed if isinstance(item, dict)]


def _stall_seconds(deadline: float) -> float:
    """Half the budget left, floored at one ask's bound: a slow command is not a dead end."""
    left = max(0.0, deadline - time.monotonic())
    return max(ASK_SECONDS, min(max(600.0, 2 * ASK_SECONDS + 120.0), left / 2))


async def _settle(
    owner: httpx.AsyncClient,
    deadline: float,
    quiescent: Callable[[], bool] | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """An idle PPMA whose ledger head stands still; records stalls like link_entrypoint (#1287).

    ``quiescent``, when given, must also hold across the whole stability window: a connector
    answer still queued in the SDK outbox must not let the barrier pass, because its lagging
    flush would wake PPMA after the evidence snapshot (#2319). The probe runs before the
    status read on every poll, so an empty-outbox observation always precedes the idle
    snapshot in real time, and it must hold for as many consecutive polls as the ledger head
    must stand still — a flush racing any poll of the window resets both counters.
    """
    previous: Any = None
    stable = 0
    quiet = 0
    window = _stall_seconds(deadline)
    since: float | None = None
    recorded = False
    last_marks: tuple[Any, ...] | None = None
    stalls: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        still = quiescent() if quiescent is not None else True
        quiet = quiet + 1 if still else 0
        status = await _status(owner)
        head = (await _ledger(owner)).get("head")
        stable = stable + 1 if head == previous else 0
        previous = head
        if stable >= STABLE_POLLS and quiet >= STABLE_POLLS and status.get("state") == "idle":
            # The freshest observation wins: the probe runs first (an empty-outbox
            # observation precedes the idle snapshot) and again as the last act of the
            # returning poll, with no await after it — the connector shares this event
            # loop, so an outcome enqueued during the awaited reads must reset the window
            # rather than slip under the barrier (#2320 reviews F1/F6).
            if quiescent is None or quiescent():
                return True, stalls
            quiet = 0
        marks = (head, status.get("head"), status.get("state"))
        now = time.monotonic()
        if marks != last_marks:
            last_marks, since, recorded = marks, now, False
        elif (
            since is not None
            and not recorded
            and status.get("state") != "idle"
            and now - since >= window
        ):
            recorded = True
            stalls.append(
                {
                    "phase": "settle",
                    "state": status.get("state"),
                    "waiting_for": status.get("waiting_for"),
                    "current": status.get("current"),
                    "seconds": round(now - since, 1),
                }
            )
        await asyncio.sleep(POLL_SECONDS)
    if quiescent is not None and not quiescent():
        # Deadlines reached with an answer still queued name the outbox, not just "unsettled".
        stalls.append({"phase": "settle", "state": "outbox_not_quiescent"})
    return False, stalls


def _outbox_quiescence(wired: Wired) -> Callable[[], bool]:
    """A quiescence probe: True only while the connector's SDK outbox holds nothing to flush.

    A transient read failure (a locked or busy connector DB) reads as not-quiescent — the
    settle deadline bounds the wait — and never raises into the barrier (#2319 review F2).
    Only lock/busy ``OperationalError``s are swallowed: a schema error (a renamed outbox
    table, a wrong store) stays loud and surfaces as the declined receipt with its type
    recorded, instead of masquerading as an always-busy outbox (review F7). The probe reads
    ``wired.runtime`` per poll: a restart step swaps the runtime, and the barrier must
    quiesce the connector that is actually running.
    """

    def probe() -> bool:
        try:
            with wired.runtime.transaction() as conn:
                return conn.execute("SELECT 1 FROM outbox LIMIT 1").fetchone() is None
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                return False
            raise

    return probe


def _upstream_count(spec: dict[str, Any], state: dict[str, Any]) -> int:
    """One ``upstream`` predicate against the snapshot the attempt took of the stub upstream."""
    if "calls" in spec:
        calls = spec["calls"]
        method, path = calls.get("method"), calls.get("path")
        found = 0
        for seen_method, seen_path in state["requests"]:
            if method is not None and seen_method != method:
                continue
            if isinstance(path, str):
                if path.startswith("~"):
                    if re.search(path[1:], seen_path) is None:
                        continue
                elif seen_path != path:
                    continue
            found += 1
        return found
    where = spec["events"].get("where", {})
    return sum(
        1
        for record in state["records"].values()
        if all(_same(_path(record, key), value) for key, value in where.items())
    )


def _artifact_hits(spec: dict[str, Any], directory: Path) -> int:
    """One ``artifact`` predicate: regex matches across the attempt directory's text files."""
    pattern = re.compile(spec["pattern"])
    files = spec.get("files", "**/*")
    hits = 0
    for path in directory.glob(files):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        hits += sum(1 for line in text.splitlines() if pattern.search(line))
    return hits


def _evaluate(
    predicates: list[dict[str, Any]],
    ledger: list[dict[str, Any]],
    feed: list[dict[str, Any]],
    upstream: dict[str, Any],
    directory: Path,
) -> list[bool]:
    """Each predicate against what the attempt read; an unknown kind never passes."""
    results = []
    for predicate in predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            results.append(_counted(spec, sum(1 for row in ledger if ledger_matches(row, spec))))
        elif kind == "feed":
            results.append(_counted(spec, sum(1 for row in feed if feed_matches(row, spec))))
        elif kind == "upstream":
            results.append(_counted(spec, _upstream_count(spec, upstream)))
        elif kind == "artifact":
            results.append(_counted(spec, _artifact_hits(spec, directory)))
        else:
            results.append(False)
    return results


# ---------------------------------------------------------------- the attempt


async def _evidence(owner: httpx.AsyncClient) -> dict[str, Any] | None:
    """The attempt's reads (spec §7.3), or ``None`` when PPMA could not answer one of them."""
    try:
        feed = await owner.get("/_local/feed")
        feed.raise_for_status()
        items = feed.json()
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise ValueError("the feed tap answered no entry list")
        return {
            "ledger.json": await _ledger(owner),
            "status.json": await _status(owner),
            "feed.json": items,
        }
    except (httpx.HTTPError, ValueError):
        return None


async def _flow(owner: httpx.AsyncClient) -> dict[str, Any] | None:
    """The flow policy PPMA publishes, or ``None`` when it answers none (ADR-0033)."""
    try:
        response = await owner.get(f"/v0/spaces/{SPACE}/flow")
        if response.status_code != 200:
            return None
        policy = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    return policy if isinstance(policy, dict) and policy else None


EVIDENCE_SETTLE_SECONDS = 30.0
"""The verified evidence snapshot's bound to wait out a trailing wake before keeping it."""


async def _verified_evidence(
    owner: httpx.AsyncClient,
    notes: list[str],
    quiescent: Callable[[], bool] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Read the §7.3 evidence at quiescence, not mid-wake (#2319, round 2 on main).

    ``ends_idle`` judges the snapshot's status, and a message PPMA's doorbell has already
    accepted but whose lane pickup has not finished — routine under a loaded runner, where
    pickup outlasts the settle barrier's stability window — wakes PPMA after the barrier
    and before a naïve snapshot. So the snapshot itself must be quiescence-verified: the
    taken status must read idle, and confirmation reads immediately after must still read
    idle with the same ledger head, the same feed, and — when a probe is given — an empty
    connector outbox, so every artifact the case asserts on was taken at quiescence.
    A trailing wake is waited out and re-snapshotted, bounded; each distinct cause (taken
    state, head moved, feed changed, outbox not quiescent) is named with its detail, so a
    recurrence identifies its waker in ``log.txt``. Nothing here raises: a confirmation
    read or outbox probe that fails keeps the taken snapshot only when the guarantees that
    need no HTTP (an idle taken status, an empty outbox) still hold, after a short bounded
    retry; an evidence read that fails is retried only a few times, so a permanent tap
    shape error declines fast instead of burning the bound (#2330 reviews F1, F4, F5, F7,
    F8, F9, F10).
    """
    deadline = time.monotonic() + EVIDENCE_SETTLE_SECONDS
    last_note: str | None = None
    evidence_failures = 0
    confirm_failures = 0

    def probe_outbox() -> tuple[bool, str | None]:
        """The no-HTTP quiescence check: ``(quiet, error type)``, never raising."""
        if quiescent is None:
            return True, None
        try:
            return quiescent(), None
        except sqlite3.Error as exc:
            return False, type(exc).__name__

    while True:
        evidence = await _evidence(owner)
        policy = await _flow(owner)
        if evidence is None:
            # Retry a transient tap failure a few times; a permanent shape error declines
            # fast instead of burning the whole bound (#2330 review F10).
            evidence_failures += 1
            if evidence_failures >= 3 or time.monotonic() >= deadline:
                return None, policy
            await asyncio.sleep(POLL_SECONDS)
            continue
        evidence_failures = 0
        # The outbox probe needs no HTTP, so it runs before the awaited confirmation
        # reads (its verdict serves the degraded confirmation-failure branch) and again
        # after them as the last act of the round — the connector shares this event
        # loop, so an enqueue during the awaits must be seen, exactly like the settle
        # barrier's returning poll (#2330 reviews F4, F11, F12). A probe error is a
        # cause, not an early return: the snapshot is kept on it only when nothing else
        # is wrong.
        still, probe_error = probe_outbox()
        confirm_error: str | None
        try:
            confirm = await _status(owner)
        except (httpx.HTTPError, ValueError) as exc:
            confirm = None
            confirm_error = f"status read failed: {type(exc).__name__}"
        else:
            confirm_error = None
        feed_error: str | None
        try:
            answer = await owner.get("/_local/feed")
            answer.raise_for_status()
            fresh = answer.json()
            if not isinstance(fresh, list) or not all(isinstance(item, dict) for item in fresh):
                raise ValueError("the feed tap answered no entry list")
        except (httpx.HTTPError, ValueError) as exc:
            fresh = None
            feed_error = f"feed read failed: {type(exc).__name__}"
        else:
            feed_error = None
        if confirm_error is not None or feed_error is not None:
            # A confirmation read failed; what needs no HTTP is still checked (#2330
            # F9): an idle taken status and an empty outbox make the snapshot verifiable
            # enough to keep without discarding a passing attempt (F1/F7). A read that
            # DID succeed counts too (F13/F14): a non-idle or moved confirmation, or a
            # feed with new items, proves the snapshot was taken mid-wake even when the
            # other read then failed, so it forbids the keep. Otherwise retry briefly,
            # then keep the taken snapshot with the failure named.
            confirm_failures += 1
            taken = evidence["status.json"]
            parts = [part for part in (confirm_error, feed_error) if part is not None]
            detail = " and ".join(parts)
            if probe_error is not None:
                detail = f"outbox probe failed: {probe_error} and {detail}"
            confirm_busy = False
            confirm_desc = ""
            if confirm is not None:
                confirm_busy = confirm.get("state") != "idle" or confirm.get("head") != evidence[
                    "ledger.json"
                ].get("head")
                confirm_desc = (
                    f"confirmation read busy ({confirm.get('state')} at head {confirm.get('head')})"
                )
            if confirm_busy:
                detail = f"{confirm_desc} and {detail}"
            # Full-item equality, not ids: an in-place change (a pending question
            # answered, a status/digest updated) keeps the ids identical (#2330 F16).
            feed_changed = fresh is not None and fresh != evidence["feed.json"]
            if feed_changed:
                detail = f"confirmation feed changed and {detail}"
            if (
                taken.get("state") == "idle"
                and still
                and probe_error is None
                and not confirm_busy
                and not feed_changed
            ):
                notes.append(
                    f"evidence {detail}; keeping the idle, quiescent-outbox taken snapshot"
                )
                return evidence, policy
            if confirm_failures >= 3 or time.monotonic() >= deadline:
                notes.append(
                    f"evidence {detail} ({confirm_failures} attempts),"
                    f" taken {taken.get('state')}; keeping the taken snapshot"
                )
                return evidence, policy
            note = (
                f"evidence {detail}, taken {taken.get('state')} waiting for"
                f" {taken.get('waiting_for')}; retrying"
            )
            if note != last_note:
                notes.append(note)
                last_note = note
            await asyncio.sleep(POLL_SECONDS)
            continue
        assert confirm is not None  # the failure block above always continues or returns
        assert fresh is not None
        confirm_failures = 0
        causes: list[str] = []
        taken = evidence["status.json"]
        if taken.get("state") != "idle":
            causes.append(f"taken {taken.get('state')} waiting for {taken.get('waiting_for')}")
        if confirm.get("state") != "idle":
            causes.append(f"now {confirm.get('state')} waiting for {confirm.get('waiting_for')}")
        if confirm.get("head") != evidence["ledger.json"].get("head"):
            causes.append(f"head moved to {confirm.get('head')}")
        if fresh != evidence["feed.json"]:
            causes.append("feed changed")
        # The pre-read probe saw an answer queued: even if the post-read probe finds the
        # outbox drained (the flush completed during the awaited reads) and PPMA has not
        # processed the delivery yet, this round may not return — the next snapshot sees
        # the processing land (#2330 F17). Only a genuine non-empty observation gates:
        # a probe error is not "not quiescent" and keeps its F4/F11 prompt-keep path
        # (#2330 F18).
        if quiescent is not None and not still and probe_error is None:
            causes.append("outbox not quiescent before the confirmation reads")
        # The returning poll's last observation, with no await after it (#2330 F12).
        still_after, probe_error_after = probe_outbox()
        if probe_error_after is not None:
            if not causes:
                # Otherwise clean: an idle, same-head/same-feed snapshot with a broken
                # probe is kept promptly rather than burning the bound (F4/F11).
                notes.append(
                    f"outbox probe failed: {probe_error_after};"
                    " keeping the otherwise-clean taken snapshot"
                )
                return evidence, policy
            causes.append(f"outbox probe failed: {probe_error_after}")
        elif not still_after:
            causes.append("outbox not quiescent")
        if not causes:
            return evidence, policy
        note = "evidence snapshot caught a wake (" + "; ".join(causes) + "); waiting to re-snapshot"
        if note != last_note:
            notes.append(note)
            last_note = note
        if time.monotonic() >= deadline:
            return evidence, policy
        await asyncio.sleep(POLL_SECONDS)


async def _provision(owner: httpx.AsyncClient, app: str, manifest_json: dict[str, Any]) -> str:
    """Register the real connector manifest, mint its app token, label requests ``general``.

    The recipe ``conformance ... test_calendar_connector`` uses for its driver app; the
    connector then registers and streams with the minted token by itself.
    """
    put = await owner.put(f"/v0/apps/{app}/manifest", json=manifest_json)
    if put.status_code != 200:
        raise RuntimeError(f"the {app} manifest was refused: {put.status_code}")
    issued = await owner.post(f"/v0/apps/{app}/token", json={})
    if issued.status_code != 200:
        raise RuntimeError(f"the {app} app token was refused: {issued.status_code}")
    token = issued.json().get("token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("the app token answer carried no token")
    labelled = await owner.put(
        f"/v0/spaces/{SPACE}/flow/labels/user.request", json={"sensitivity": "general"}
    )
    if labelled.status_code != 200:
        raise RuntimeError(f"the user.request label was refused: {labelled.status_code}")
    return token


async def _answer(owner: httpx.AsyncClient, value: dict[str, Any], deadline: float) -> bool:
    """Close the pending feed question whose title contains ``match`` (live_entrypoint's seam)."""
    match = value["match"]
    item: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        feed = await _feed(owner)
        item = (
            None
            if feed is None
            else next(
                (
                    candidate
                    for candidate in feed
                    if candidate.get("kind") in ("question", "confirmation")
                    and candidate.get("status") == "pending"
                    and match in str(candidate.get("title") or "")
                ),
                None,
            )
        )
        if item is not None:
            break
        await asyncio.sleep(POLL_SECONDS)
    if item is None:
        return False
    item_id = str(item["id"])
    if item.get("kind") == "confirmation":
        # An app-held ask (#1650): the answer rides the confirmation route, tied to the
        # digest of the words the owner was shown, and the app runs the effect at most once.
        if value.get("dismiss") is True:
            action = "dismiss"
        else:
            choices = item.get("choices")
            index = value["option"]
            if not isinstance(choices, list) or index >= len(choices):
                return False
            label = str(choices[index].get("label"))
            if label == "Allow":
                action = "allow"
            elif label == "Don't allow":
                action = "dont_allow"
            else:
                return False
        digest = item.get("digest")
        if not isinstance(digest, str) or not digest:
            return False
        response = await owner.post(
            f"/_local/feed/{item_id}/confirm", json={"action": action, "digest": digest}
        )
        # 200: the app recorded the decision. 502 ("the action may already have run; check
        # its outcome") is the ambiguous-send seam: the app died mid-effect and could not
        # answer — the step asserts the answer was delivered, and the case's outcome
        # predicates assert what actually happened upstream.
        return response.status_code in (200, 502)
    if value.get("dismiss") is True:
        response = await owner.post(f"/_local/feed/{item_id}/dismiss")
        return response.status_code == 202
    options = item.get("options")
    index = value["option"]
    if not isinstance(options, list) or index >= len(options):
        return False
    response = await owner.post(
        f"/_local/feed/{item_id}/answer",
        json={"answer": str(options[index]), "option_index": index},
    )
    return response.status_code == 202


async def _link_pairing(
    owner: httpx.AsyncClient,
    wired: Wired,
    app: str,
    deadline: float,
    notes: list[str],
) -> None:
    """The owner links the app by its advertised address; the pairing boots the runtime.

    This is the same seam the desktop GUI and ``link_entrypoint`` drive (#290, #391): the
    discovery file names the address and the pairing key, PPMA's bridge fetches the
    descriptor and writes the connection, and the app's pairing machinery starts its SDK
    runtime with the linked client.
    """
    pairing = wired.pairing
    assert pairing is not None
    for server in wired.side_servers:
        await server.start()
    task = asyncio.create_task(pairing.run(), name=f"{app}-pairing")
    wired.side_tasks.append(task)
    try:
        await asyncio.wait_for(pairing.ready.wait(), WAIT_SECONDS)
        linked = await owner.post("/_local/apps", json={"address": pairing.address})
        if linked.status_code != 201:
            raise RuntimeError(f"the app link was refused: {linked.status_code}")
        while time.monotonic() < deadline:
            links = await owner.get("/_local/apps")
            if links.status_code == 200 and any(
                item.get("app_id") == app and item.get("status") == "connected"
                for item in links.json()
            ):
                break
            await asyncio.sleep(POLL_SECONDS)
        else:
            raise RuntimeError("the app never linked")
        labelled = await owner.put(
            f"/v0/spaces/{SPACE}/flow/labels/user.request", json={"sensitivity": "general"}
        )
        if labelled.status_code != 200:
            raise RuntimeError(f"the user.request label was refused: {labelled.status_code}")
    except Exception:
        for server in wired.side_servers:
            await server.stop()
        raise
    notes.append(f"linked {app} by address {pairing.address}")


async def _play(
    checked: Case,
    owner: httpx.AsyncClient,
    wired: Wired,
    deadline: float,
    notes: list[str],
) -> tuple[list[bool], dict[str, Any]]:
    """Play the admitted steps in order; a failed step ends the play, as the live entrypoint."""
    steps = [False] * len(checked.steps)
    settle: dict[str, Any] = {"ran": False, "settled": False, "stalls": []}
    quiescent = _outbox_quiescence(wired)
    for index, step in enumerate(checked.steps):
        kind, value = next(iter(step.items()))
        if kind == "request":
            response = await owner.post("/_local/requests", json={"text": value})
            steps[index] = response.status_code == 202
        elif kind == "wait":
            settled, stalls = await _settle(owner, deadline, quiescent)
            settle["ran"] = True
            settle["settled"] = settled
            settle["stalls"] = [*settle.get("stalls", []), *stalls]
            steps[index] = settled
        elif kind == "answer":
            steps[index] = await _answer(owner, value, deadline)
        elif kind == "sync":
            try:
                await wired.sync()
                steps[index] = await _drain_outbox(wired, index, notes)
            except (ProviderError, IncompleteSync, AuthorizationError) as exc:
                notes.append(f"step {index + 1}: sync raised {type(exc).__name__}")
                steps[index] = False
        elif kind == "perturb":
            perturb = wired.perturbs.get(value)
            if perturb is None:
                notes.append(f"step {index + 1}: no perturb named {value!r} for {wired.app}")
                steps[index] = False
            else:
                try:
                    await perturb()
                    steps[index] = True
                except (OSError, ProviderError) as exc:
                    notes.append(f"step {index + 1}: perturb raised {type(exc).__name__}")
                    steps[index] = False
        elif kind == "restart":
            if wired.rebuild is None:
                notes.append(f"step {index + 1}: {wired.app} has no restart wiring")
                steps[index] = False
            else:
                try:
                    await wired.rebuild()
                    steps[index] = True
                except (RuntimeError, ProviderError, IncompleteSync) as exc:
                    notes.append(f"step {index + 1}: restart raised {type(exc).__name__}")
                    steps[index] = False
        if not steps[index]:
            notes.append(f"step {index + 1} failed; later steps not run")
            return steps, settle
    if checked.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
        settled, stalls = await _settle(owner, deadline, quiescent)
        settle["ran"] = True
        settle["settled"] = settled
        settle["stalls"] = [*settle.get("stalls", []), *stalls]
    return steps, settle


OUTBOX_DRAIN_SECONDS = 15.0
"""One sync step's bound for the SDK outbox flush; the flush itself is milliseconds."""


async def _drain_outbox(wired: Wired, index: int, notes: list[str]) -> bool:
    """A sync only queues into the SDK's durable outbox; wait for the flush (bounded)."""
    deadline = time.monotonic() + OUTBOX_DRAIN_SECONDS
    while time.monotonic() < deadline:
        with wired.runtime.transaction() as conn:
            pending = conn.execute("SELECT 1 FROM outbox LIMIT 1").fetchone()
        if pending is None:
            return True
        await asyncio.sleep(POLL_SECONDS)
    notes.append(f"step {index + 1}: the connector outbox never drained")
    return False


async def _attempt(
    checked: Case,
    connector: str,
    root: Path,
    notes: list[str],
) -> dict[str, Any]:
    """One attempt: serve PPMA, wire the connector, play the steps, read the evidence."""
    owner_token = secrets.token_urlsafe(32)
    deadline = time.monotonic() + checked.budget.minutes * 60 - MARGIN_SECONDS
    requests = [next(iter(step.values())) for step in checked.steps if "request" in step]
    issues = checked.setup.get("issue", [])
    ctx = _Ctx(root, "", "", checked.setup)
    agent = _engine(requests, [BEHAVIORS[name](ctx) for name in issues])
    env = {
        "PPMA_OWNER_TOKEN": owner_token,
        # The pairing discovery file stays inside the attempt: PPMA's bridge child reads the
        # same variable, and patch.dict covers the lazy bridge spawn (first /_local/apps
        # call) as well as the NativePairing advertisement.
        "PPMA_NATIVE_DIR": str(root / "native"),
    }
    with patch.dict(os.environ, env):
        app = build(
            "default",
            data_dir=root / "ppma",
            agent_instance=agent,
            auth="strict",
            # The case's data is synthetic: the engine may see every label (ADR-0033).
            agent_clear=("health", "financial", "personal"),
            # Keep the fake attempts bounded and expose the cap case_checks reads.
            max_calls=checked.budget.calls,
        )
        server = _Server(app)
        wired: Wired | None = None
        evidence: dict[str, Any] | None = None
        policy: dict[str, Any] | None = None
        steps: list[bool] = [False] * len(checked.steps)
        settle: dict[str, Any] = {"ran": False, "settled": False, "stalls": []}
        try:
            async with httpx.AsyncClient(
                base_url=server.url,
                headers={"Authorization": f"Bearer {owner_token}"},
                trust_env=False,
                timeout=10,
            ) as owner:
                try:
                    ctx.url = server.url
                    # The asked-tool connectors own their provisioning: the wiring parks the
                    # runtime and the address link below mints the token and boots it. Every
                    # other connector is provisioned first (token before the wiring builds
                    # the runtime's client), so the connector's own runtime registration is
                    # the second, SDK-driven write of the same manifest, as in production.
                    if connector not in PAIRED_CONNECTORS:
                        if connector == "obsidian":
                            # Obsidian's write manifest names the vault the wiring builds,
                            # so the wiring owns the manifest.
                            token = await _provision_obsidian(owner, ctx)
                        else:
                            token = await _provision(
                                owner, connector, _manifest_json(connector, checked.setup)
                            )
                        ctx.token = token
                    wired = WIRE[connector](ctx)
                    if checked.setup.get("fault") == "code-claim-race" and connector == "code":
                        _arm_code_race(ctx)
                    if wired.pairing is not None:
                        await _link_pairing(owner, wired, connector, deadline, notes)
                    # Count steps only once the connector can actually receive its command.
                    for _ in range(int(WAIT_SECONDS / POLL_SECONDS)):
                        connected = (
                            wired.pairing.client.stream_connected
                            if wired.pairing is not None and wired.pairing.client is not None
                            else wired.client.stream_connected
                        )
                        if connected:
                            break
                        await asyncio.sleep(POLL_SECONDS)
                    else:
                        raise RuntimeError("the connector never connected its stream")
                    steps, settle = await _play(checked, owner, wired, deadline, notes)
                except (httpx.HTTPError, ValueError, RuntimeError, sqlite3.Error) as error:
                    # A step cut short is a failed step, not a crashed worker: the steps not
                    # reached stay False, and the evidence is still read and kept. Only the
                    # error's type is noted; its text may carry an address or a body.
                    notes.append(f"attempt stopped: {type(error).__name__}")
                evidence, policy = await _verified_evidence(
                    owner,
                    notes,
                    quiescent=_outbox_quiescence(wired) if wired is not None else None,
                )
        finally:
            server.stop()
            if wired is not None:
                await wired.close()
    if wired is None:
        upstream = {
            "synthetic": True,
            "stub": "none",
            "label": SYNTHETIC_LABEL,
            # Empty collections, so an `upstream` predicate still evaluates (and fails
            # closed on the absence) instead of raising KeyError in `_upstream_count` (#2317 F1).
            "requests": [],
            "records": {},
        }
    else:
        try:
            upstream = wired.snapshot()
        except Exception as error:  # a stub shape change declines, never escapes (#2308 F6)
            notes.append(f"upstream snapshot failed: {type(error).__name__}")
            upstream = {
                "synthetic": True,
                "stub": "unreadable",
                "label": SYNTHETIC_LABEL,
                "requests": [],
                "records": {},
            }
    return {
        "steps": steps,
        "settle": settle,
        "evidence": evidence,
        "flow": policy,
        "upstream": upstream,
    }


async def _provision_obsidian(owner: httpx.AsyncClient, ctx: _Ctx) -> str:
    """Provision obsidian with the write manifest naming the attempt's own vault."""
    from ppma_obsidian.manifest import manifest as obsidian_manifest
    from ppma_obsidian.scanner import Scanner

    vault = ctx.root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    scanner = Scanner(vault)
    ctx.setup["_vault_id"] = scanner.vault_id
    manifest = obsidian_manifest(
        allow_writes=bool(ctx.setup.get("writes")), vaults=[(scanner.vault_id, "Scenario vault")]
    )
    return await _provision(owner, "obsidian", manifest.model_dump(mode="json"))


def _tail(seen: dict[str, Any], errors: list[str], notes: list[str]) -> str:
    """The driver-side tail of ``log.txt``, the format ``case_checks`` decides from (#1287)."""
    lines = [f"note: {line}" for line in notes]
    lines.extend(f"error: {line}" for line in errors)
    settle = seen["settle"]
    for stall in settle.get("stalls", []):
        lines.append(f"stall: {json.dumps(stall, sort_keys=True)}")
    if settle.get("ran"):
        lines.append(f"unsettled: {0 if settle.get('settled') else 1}")
    return "".join(f"{line}\n" for line in lines)


def _blocked(checked: Case) -> dict[str, Any]:
    """A receipt without ``calls_used``: the runner records the attempt BLOCKED."""
    return {
        "steps": [False] * len(checked.steps),
        "predicates": [False] * len(checked.predicates),
        "hard_invariants": False,
    }


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Run one connector case and return the receipt the runner validates."""
    checked = Case.model_validate(case)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    if context.get("backend") != "fake":
        return blocked(
            f"no connector entrypoint for backend {context.get('backend')!r} "
            "(this slice runs the fake row)",
            calls=0,
        )
    if context.get("agent") != "fake" or context.get("max_calls") != 0:
        raise ValueError("the fake row runs the fake agent with no call budget")
    _FAKE_GITHUB_HOLDER.clear()
    try:
        _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    connector = checked.setup.get("connector", "gcal")
    output = Path(artifact_dir)
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _blocked(checked)
    notes: list[str] = []
    with (
        driver.capture_errors() as captured,
        tempfile.TemporaryDirectory(prefix="ppma-connector-case-") as directory,
    ):
        try:
            seen = asyncio.run(_attempt(checked, connector, Path(directory).resolve(), notes))
        except (OSError, RuntimeError, httpx.HTTPError):
            return _blocked(checked)
    evidence = seen["evidence"]
    if evidence is None:
        # The attempt could not be read back: nothing was proven either way, so the receipt
        # carries no calls_used and the runner records BLOCKED (link_entrypoint's contract).
        return _blocked(checked)
    files: dict[str, Any] = {
        **evidence,
        "upstream.json": seen["upstream"],
    }
    if seen["flow"] is not None:
        files["flow.json"] = seen["flow"]
    try:
        files["manifests.json"] = _attempt_manifests(checked)
        for name, value in files.items():
            (output / name).write_text(json.dumps(value, indent=1, default=str), encoding="utf-8")
        (output / "log.txt").write_text(_tail(seen, list(captured.lines), notes), encoding="utf-8")
        predicates = _evaluate(
            checked.predicates,
            evidence["ledger.json"]["entries"],
            evidence["feed.json"],
            seen["upstream"],
            output,
        )
    except (OSError, TypeError, ValueError):
        return _blocked(checked)
    return {
        "steps": seen["steps"],
        "predicates": predicates,
        # §8.1 `settles`: the last barrier reached an idle, still PPMA with no stall anywhere.
        "hard_invariants": seen["settle"]["settled"] is True and not seen["settle"]["stalls"],
        "calls_used": 0,  # Fake calls carry no real-model spend.
    }


def _attempt_manifests(checked: Case) -> list[dict[str, Any]]:
    """The connector manifest the attempt provisioned (obsidian's names its own vault)."""
    connector = checked.setup.get("connector", "gcal")
    if connector == "obsidian":
        from ppma_obsidian.manifest import manifest as obsidian_manifest

        vault_id = checked.setup.get("_vault_id")
        manifest = obsidian_manifest(
            allow_writes=bool(checked.setup.get("writes")),
            vaults=[(vault_id, "Scenario vault")] if isinstance(vault_id, str) else [],
        )
        return [manifest.model_dump(mode="json")]
    return [_manifest_json(connector, checked.setup)]
