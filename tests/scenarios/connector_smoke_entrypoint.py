"""Nightly connector smokes through real connector code and local stub upstreams (#2045, M6).

One attempt is one fresh PPMA on the default path (SQLite in a temporary data dir, strict auth,
the fake agent, zero model calls) served on loopback, plus one real connector running in-process
against the connector's own checked-in stub upstream — the same pattern
``connector_entrypoint.py`` established for the gcal weekly slice (#2050), generalized to every
connector that can run on the required Linux row. Each supported connector gets one required-row
daily sense-or-effect smoke; macOS-only EventKit is honestly outside that row and keeps its
optional Mac checklist instead (owner decision 6, docs/plans/2026-10-26-scenario-catalogue.md §5).

What a case may declare is deliberately narrow and refused before anything is built
(:func:`_admit`): ``setup.connector`` names one of :data:`CONNECTORS` with an optional ``grant``
(``revoked`` is admitted only where the stub upstream answers ``401``); steps are ``sync`` /
``wait: settled`` for sense smokes (at least one ``sync``) or exactly one ``request`` plus
``sync`` / ``wait`` for effect smokes; predicates are ``ledger``/``feed`` (read off ``/_local``
like the live entrypoint), ``upstream`` (the stub upstream's counted provider calls or stored
records, so a case proves the actual operation landed — or did not land — upstream) and
``artifact`` greps of the attempt directory, e.g. the no-token-leak check and the synthetic
receipt label. The four §7.3 evidence files, the published flow policy as ``flow.json``, the
connector manifest as ``manifests.json`` and the upstream snapshot as ``upstream.json`` are
written before the predicates are evaluated; ``upstream.json`` always carries
``"synthetic": true`` and a label naming the stub, so a fake-upstream receipt is never
presentable as genuine external-provider E2E (#2045 acceptance).

A revoked grant inverts one step's meaning, and the case's comment says so: the ``sync`` step
passes only when the connector's SDK refuses the provider's ``401``; an accepted revoked grant
fails the step, and the predicates still prove the provider was asked (its request log) while
nothing landed (no events, no records).

Link/unlink and the native pairing seam are deliberately not rerun here: they are exercised
against strict PPMA by the tier-1 gate ``make conformance-linking``
(``scripts/conformance_linking.py`` with ``tests/native_app``) and the ``linking-native-app``
scenario. Cases cite those files in ``source_tests`` as the in-suite evidence; token revocation
is observed nightly through the real SDK/PPMA boundary by the ``gmail`` revoked-grant row.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import secrets
import sqlite3
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from ppma_bridge.client import ContractClient
from ppma_bridge.google.auth import AuthorizationError
from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, ManualClock

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports import AskRequest
from tests.api import system_helpers as v0
from tests.scenarios.connector_entrypoint import (
    CLOCK_START as _CLOCK,
)
from tests.scenarios.connector_entrypoint import (
    MARGIN_SECONDS,
    POLL_SECONDS,
    WAIT_SECONDS,
    Unsupported,
    _blocked,
    _evaluate,
    _Server,
    _settle,
    _tail,
    _verified_evidence,
)
from tests.scenarios.live_entrypoint import (
    FEED_FIELDS,
    LEDGER_FIELDS,
    blocked,
)
from tests.scenarios.schema import Case
from tests.soak import driver

SPACE = "me"
CONNECTORS = frozenset({"gcal", "gmail", "anki", "obsidian", "feishu", "outlook", "code"})
"""Connectors with a required-row (Linux) smoke; eventkit is macOS-only and excluded."""

REVOKED_GRANT_CONNECTORS = frozenset({"gmail"})
"""Bearer-grant connectors whose stub upstream answers ``401`` for a revoked token."""

EFFECT_CONNECTORS = frozenset({"outlook", "code"})
"""Connectors whose nightly smoke is an effect (command executed upstream), not a sense."""

SMOKE_TITLE = "Scenario connector smoke"
SMOKE_SUBJECT = "Scenario connector smoke mail"
SMOKE_NOTE = "scenario-smoke-note"
SMOKE_CHAT = "oc_smoke_chat"
SYNTHETIC_LABEL = (
    "SYNTHETIC upstream: the connector ran against its checked-in stub provider "
    "(httpx MockTransport / loopback fake), never a real external account; this receipt is "
    "not genuine external-provider E2E evidence."
)


class _SilentAsker:
    """The Asker protocol answering nothing: smokes never show dialogs."""

    async def notify(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    async def choose(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None

    async def text(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None

    async def pick(self, *_args: Any, **_kwargs: Any) -> str | None:
        return None


# ---------------------------------------------------------------- the fake engines


def _extract(request: AskRequest) -> dict[str, Any]:
    """The engine's extract shape, copied from connector_entrypoint's scripted engine."""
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


def _silent_agent() -> FakeAgent:
    """One scripted fake engine that decides nothing and extracts one generic record."""
    return FakeAgent(
        {
            "command.decide": lambda _request: v0.SILENT_DECIDE,
            "ingest.extract": _extract,
        }
    )


def _effect_agent(command: dict[str, Any]) -> FakeAgent:
    """One scripted fake engine: the case's single request earns exactly one command."""
    stage = 0

    def decide(_request: AskRequest) -> dict[str, Any]:
        nonlocal stage
        if stage == 1:
            stage = 2
            return v0.decide(
                [
                    v0.notify(
                        [],
                        target="inbox",
                        title="Connector request",
                        body="Your connector request is being handled.",
                    )
                ],
                silence=None,
            )
        if stage != 0:
            return v0.SILENT_DECIDE
        stage = 1
        return v0.decide([command], silence=None)

    return FakeAgent(
        {
            "command.decide": decide,
            "ingest.extract": _extract,
        }
    )


# ---------------------------------------------------------------- checked-in stubs


def _load_checkout_module(key: str, source: Path) -> Any:
    """Load one connector test module that has no importable package path.

    The stubs live in ``connectors/*/tests`` (pytest rootdir-relative, no package), so the
    entrypoint loads the checked-in file itself instead of copying it; the loaded module is
    cached for the process.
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
            # A failed load must not poison the process: the next case retries the real
            # error instead of inheriting a half-initialized module (#2308 review F4).
            sys.modules.pop(key, None)
            raise
    return sys.modules[key]


_CONNECTORS_TESTS = Path(__file__).resolve().parents[2] / "connectors"


def _fake_anki() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_anki", _CONNECTORS_TESTS / "anki" / "tests" / "fake_anki.py"
    )
    return module.FakeAnki()


def _fake_graph() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_graph", _CONNECTORS_TESTS / "outlook" / "tests" / "test_graph.py"
    )
    return module.FakeGraph()


# ---------------------------------------------------------------- per-connector wiring


@dataclass
class Wired:
    """One connector instance mid-attempt: runtime task, sync entry and upstream snapshot."""

    app: str
    runtime: AppRuntime
    running: asyncio.Task[None]
    sync: Callable[[], Awaitable[Any]]
    snapshot: Callable[[], dict[str, Any]]
    client: ContractClient
    extra: Callable[[], Awaitable[None]]

    async def close(self) -> None:
        self.running.cancel()
        await asyncio.gather(self.running, return_exceptions=True)
        self.runtime.close()
        await self.extra()


def _client(url: str, token: str, app: str, version: str | None = None) -> ContractClient:
    kwargs: dict[str, Any] = {"trust_env": False}
    if version is not None:
        kwargs["app_version"] = version
    return ContractClient(url, token, space=SPACE, app=app, **kwargs)


def _synthetic(state: dict[str, Any], stub: str) -> dict[str, Any]:
    """Label one upstream snapshot as synthetic, never genuine provider E2E (#2045)."""
    return {"synthetic": True, "stub": stub, "label": SYNTHETIC_LABEL, **state}


class _RevokedTokens:
    """A grant the provider refuses with ``401``, like the connector's own tests inject."""

    async def token(self, *, force: bool = False) -> str:
        return "offline-revoked-token"


class _CalendarTokens:
    async def token(self, *, force: bool = False) -> str:
        from ppma_conformance.fake_calendar import FAKE_TOKEN

        return FAKE_TOKEN


class _GmailTokens:
    async def token(self, *, force: bool = False) -> str:
        from ppma_conformance.fake_gmail import TOKEN

        return TOKEN


def _google_http(base: str, api_path: str, tokens: Any, respond: Any) -> Any:
    from ppma_bridge.google.http import GoogleHTTP

    return GoogleHTTP(
        base,
        tokens,
        api_path=api_path,
        transport=httpx.MockTransport(respond),
    )


async def _wire_gcal(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del seed  # the gcal row is sense-only: the stub always holds one synthetic event.
    from ppma_gcal import CalendarConnector
    from ppma_gcal.api import CalendarAPI
    from ppma_gcal.models import manifest as gcal_manifest

    from ppma_conformance.fake_calendar import FakeCalendar

    manifest = gcal_manifest()
    upstream = FakeCalendar()
    start = _smoke_start()
    upstream.edit(
        "smoke-gcal-event",
        summary=SMOKE_TITLE,
        start={"dateTime": start.isoformat()},
        end={"dateTime": (start + _HOUR).isoformat()},
    )
    client = _client(url, token, "gcal")
    runtime = AppRuntime(manifest, client, root / "gcal.sqlite", ManualClock(_CLOCK))
    connector = CalendarConnector(
        runtime,
        CalendarAPI(
            _google_http(
                "https://www.googleapis.com/calendar/v3",
                "/calendar/v3",
                _RevokedTokens() if grant == "revoked" else _CalendarTokens(),
                upstream.respond,
            )
        ),
        clock=ManualClock(_CLOCK),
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


async def _wire_gmail(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del seed  # the gmail row is sense-only: the stub always holds one synthetic mail.
    from ppma_gmail.api import GmailAPI
    from ppma_gmail.connector import GmailConnector
    from ppma_gmail.models import manifest as gmail_manifest

    from ppma_conformance.fake_gmail import FakeGmail

    manifest = gmail_manifest()
    upstream = FakeGmail()
    upstream.receive("smoke-mail-1", SMOKE_SUBJECT)
    client = _client(url, token, "gmail")
    runtime = AppRuntime(manifest, client, root / "gmail.sqlite")
    http = _google_http(
        "https://gmail.googleapis.com/gmail/v1",
        "/gmail/v1",
        _RevokedTokens() if grant == "revoked" else _GmailTokens(),
        upstream.respond,
    )
    connector = GmailConnector(runtime, GmailAPI(http))
    running = asyncio.create_task(runtime.run(), name="gmail-runtime")

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in upstream.requests],
                "records": upstream.records,
            },
            "ppma_conformance.fake_gmail.FakeGmail",
        )

    return Wired("gmail", runtime, running, connector.sync, snapshot, client, client.aclose)


async def _wire_anki(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del grant, seed  # AnkiConnect has no bearer grant; a sense wiring always seeds.
    from ppma_anki import tools as anki_tools
    from ppma_anki.client import AnkiConnect
    from ppma_anki.connector import Connector
    from ppma_anki.manifest import APP, VERSION
    from ppma_anki.manifest import manifest as anki_manifest

    manifest = anki_manifest(allow_writes=False)
    fake = _fake_anki()
    _note_id, card_id = fake.note("Default", fields={"Front": SMOKE_TITLE})
    fake.review("Default", card_id, review_id=9_000_000_000_000)
    client = _client(url, token, APP, VERSION)
    runtime = AppRuntime(manifest, client, root / "anki.sqlite")
    anki = AnkiConnect(transport=fake.transport())
    connector = Connector(runtime, anki, ["Default"], poll_seconds=3600.0)
    anki_tools.register(runtime, connector, allow_writes=False)
    running = asyncio.create_task(runtime.run(), name="anki-runtime")

    async def sync() -> Any:
        return await connector.sync_once()

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [["POST", f"/anki/{action}"] for action in fake.calls],
                "records": fake.notes,
            },
            "connectors/anki/tests/fake_anki.py FakeAnki",
        )

    async def extra() -> None:
        await anki.aclose()
        await client.aclose()

    return Wired(APP, runtime, running, sync, snapshot, client, extra)


async def _wire_obsidian(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del grant, seed  # A local vault has no bearer grant; a sense wiring always seeds.
    from ppma_obsidian.connector import Connector
    from ppma_obsidian.manifest import APP, MANIFEST, VERSION
    from ppma_obsidian.scanner import Scanner

    vault = root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    (vault / f"{SMOKE_NOTE}.md").write_text("# Scenario smoke note\n", encoding="utf-8")
    client = _client(url, token, APP, VERSION)
    runtime = AppRuntime(MANIFEST, client, root / "obsidian.sqlite")
    connector = Connector(runtime, [Scanner(vault)], poll_seconds=3600.0)
    running = asyncio.create_task(runtime.run(), name="obsidian-runtime")

    async def sync() -> Any:
        return await connector.sync_once()

    def snapshot() -> dict[str, Any]:
        records = {
            str(path.relative_to(vault)): {"content": path.read_text(encoding="utf-8")}
            for path in sorted(vault.rglob("*"))
            if path.is_file()
        }
        return _synthetic({"requests": [], "records": records}, "a synthetic local vault")

    return Wired(APP, runtime, running, sync, snapshot, client, client.aclose)


async def _wire_feishu(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del grant, seed  # The fake validates the app secret; a sense wiring always seeds.
    from ppma_conformance.fake_feishu import APP_ID, APP_SECRET, FakeFeishu
    from ppma_feishu.api import FeishuAPI
    from ppma_feishu.connector import FeishuConnector
    from ppma_feishu.credentials import Credentials
    from ppma_feishu.manifest import APP, VERSION
    from ppma_feishu.manifest import manifest as feishu_manifest

    manifest = feishu_manifest()
    upstream = FakeFeishu()
    upstream.add_chat(SMOKE_CHAT, "Scenario smoke chat")
    upstream.receive(SMOKE_CHAT, "Scenario smoke message from a colleague")
    client = _client(url, token, APP, VERSION)
    clock = ManualClock(upstream.now)
    runtime = AppRuntime(manifest, client, root / "feishu.sqlite", clock)
    api = FeishuAPI(
        Credentials(APP_ID, APP_SECRET),
        transport=httpx.MockTransport(upstream.respond),
    )
    connector = FeishuConnector(runtime, api, clock=clock, poll_interval=3600.0)
    running = asyncio.create_task(runtime.run(), name="feishu-runtime")

    def snapshot() -> dict[str, Any]:
        return _synthetic(
            {
                "requests": [list(row) for row in upstream.requests],
                "records": {
                    chat: {"messages": len(messages)} for chat, messages in upstream.history.items()
                },
            },
            "ppma_conformance.fake_feishu.FakeFeishu",
        )

    async def extra() -> None:
        await api.aclose()
        await client.aclose()

    return Wired(APP, runtime, running, connector.sync, snapshot, client, extra)


async def _wire_outlook(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del grant  # The smoke uses one fixed token; the fake Graph ignores the bearer.
    from ppma_outlook.connector import Connector
    from ppma_outlook.graph import GraphStore
    from ppma_outlook.manifest import APP, VERSION

    class Fixed:
        async def token(self) -> str:
            return "offline-graph-access-token"

    graph = _fake_graph()
    if seed:
        start = _smoke_start()
        graph.events["cal-home"].append(
            {
                "id": "smoke-graph-event",
                "subject": SMOKE_TITLE,
                "start": {"dateTime": start.isoformat(), "timeZone": "UTC"},
                "end": {"dateTime": (start + timedelta(hours=1)).isoformat(), "timeZone": "UTC"},
                "isAllDay": False,
                "createdDateTime": start.isoformat(),
            }
        )
    client = _client(url, token, APP, VERSION)
    # The pairing advertise address is where PPMA would reach this connector's pairing
    # routes; the smoke never starts pairing, but it must still be this attempt's own
    # loopback port, never a fixed one another local service could own (#2308 review F2).
    from scripts.conformance_linking import free_port

    connector = Connector(
        GraphStore(Fixed(), transport=graph.transport()),
        root / "outlook",
        f"http://127.0.0.1:{free_port()}",
        clock=lambda: _CLOCK,
        poll_seconds=3600.0,
        asker=_SilentAsker(),
    )
    connector.runtime.replace_client(client)
    running = asyncio.create_task(connector.runtime.run(), name="outlook-runtime")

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

    return Wired(APP, connector.runtime, running, connector.sync, snapshot, client, client.aclose)


async def _wire_code(url: str, token: str, root: Path, grant: str, seed: bool) -> Wired:
    del grant, seed  # No user grant; an effect wiring seeds nothing upstream.
    from ppma_code.app import CodeApp
    from ppma_code.github import GitHub
    from ppma_code.manifest import APP, MANIFEST, VERSION
    from ppma_code.sensor import Sensor
    from ppma_code.tools import Tools

    fake = _fake_github()
    # The draft flow reads the PR's review list before writing; the fake is a plain dict.
    fake.reviews[101] = []
    github = GitHub("offline-github-token", transport=httpx.MockTransport(fake.handler))
    client = _client(url, token, APP, VERSION)
    clock = ManualClock(_CLOCK)
    runtime = AppRuntime(MANIFEST, client, root / "code.sqlite", clock)
    app = CodeApp(runtime, Sensor([], github, clock.now), Tools(github), _SilentAsker(), clock)
    running = asyncio.create_task(runtime.run(), name="code-runtime")

    def snapshot() -> dict[str, Any]:
        # FakeGitHub.writes is (kind, path, body) and does not record the HTTP method; map
        # each known write kind to its one real method so a method predicate can still fail
        # on a wrong method (#2308 review F3). An unknown kind keeps its name and matches no
        # method predicate, failing closed.
        methods = {
            "open_issue": "POST",
            "start": "POST",
            "comment": "POST",
            "update": "PUT",
            "delete": "DELETE",
            "uncomment": "DELETE",
        }
        return _synthetic(
            {
                "requests": [
                    [methods.get(kind, str(kind)), path] for kind, path, _body in fake.writes
                ],
                "records": {"issues": fake.pulls},
            },
            "connectors/code/tests/conftest.py FakeGitHub",
        )

    async def extra() -> None:
        await github.aclose()
        await client.aclose()

    return Wired(APP, runtime, running, app.poll_once, snapshot, client, extra)


_FAKE_GITHUB_HOLDER: dict[str, Any] = {}


def _fake_github() -> Any:
    module = _load_checkout_module(
        "ppma_scenario_fake_github", _CONNECTORS_TESTS / "code" / "tests" / "conftest.py"
    )
    if "fake" not in _FAKE_GITHUB_HOLDER:
        _FAKE_GITHUB_HOLDER["fake"] = module.FakeGitHub()
    return _FAKE_GITHUB_HOLDER["fake"]


WIRE: dict[str, Callable[[str, str, Path, str, bool], Awaitable[Wired]]] = {
    "gcal": _wire_gcal,
    "gmail": _wire_gmail,
    "anki": _wire_anki,
    "obsidian": _wire_obsidian,
    "feishu": _wire_feishu,
    "outlook": _wire_outlook,
    "code": _wire_code,
}


def _manifest_json(connector: str) -> dict[str, Any]:
    """The north-contract manifest one connector provisions, as checked-in JSON."""
    if connector == "gcal":
        from ppma_gcal.models import manifest as gcal_manifest

        return gcal_manifest().model_dump(mode="json")
    if connector == "gmail":
        from ppma_gmail.models import manifest as gmail_manifest

        return gmail_manifest().model_dump(mode="json")
    if connector == "anki":
        from ppma_anki.manifest import manifest as anki_manifest

        return anki_manifest(allow_writes=False).model_dump(mode="json")
    if connector == "obsidian":
        from ppma_obsidian.manifest import MANIFEST

        return MANIFEST.model_dump(mode="json")
    if connector == "feishu":
        from ppma_feishu.manifest import manifest as feishu_manifest

        return feishu_manifest().model_dump(mode="json")
    if connector == "outlook":
        from ppma_outlook.manifest import MANIFEST

        return MANIFEST.model_dump(mode="json")
    if connector == "code":
        from ppma_code.manifest import MANIFEST

        return MANIFEST.model_dump(mode="json")
    raise Unsupported(f"no manifest for connector {connector!r}")


def _effect_command(connector: str) -> dict[str, Any]:
    """The one command an effect smoke's scripted engine issues."""
    if connector == "outlook":
        start = (_CLOCK + timedelta(days=1)).replace(microsecond=0)
        return {
            "target": "outlook",
            "type": "outlook.add_block",
            "about": [],
            "args": {
                "title": SMOKE_TITLE,
                "start": start.isoformat(),
                "end": (start + _HOUR).isoformat(),
            },
            "confidence": 0.9,
            "reason": "The request asked for one calendar block.",
        }
    if connector == "code":
        # threshold 0.5 (EXTERNAL): PPMA's calibrated confidence for a 0.9 raw fake command
        # tops out at 0.7 (prior 0.5, raw_weight <= 0.5), so a higher-threshold write such as
        # open_issue (0.85) would be asked and stall the row; drafting a pending review
        # comment stays auto-executable while still writing upstream through the real tool.
        return {
            "target": "code",
            "type": "code.draft_review_comment",
            "about": [],
            "args": {
                "repo": "smoke-owner/scenario-repo",
                "number": 101,
                "body": "A synthetic review draft from the nightly connector smoke.",
            },
            "confidence": 0.9,
            "reason": "The request asked for one drafted review comment.",
        }
    raise Unsupported(f"no effect smoke wired for connector {connector!r}")


# ---------------------------------------------------------------- admission


def _admit(case: Case) -> str:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if extra := set(case.setup) - {"connector", "grant"}:
        raise Unsupported(f"setup keys {sorted(extra)}")
    connector = case.setup.get("connector")
    if not isinstance(connector, str) or connector not in CONNECTORS:
        raise Unsupported(f"connector {connector!r} (supported: {sorted(CONNECTORS)})")
    grant = case.setup.get("grant", "valid")
    if grant not in ("valid", "revoked"):
        raise Unsupported("grant must be valid or revoked")
    if grant == "revoked" and connector not in REVOKED_GRANT_CONNECTORS:
        raise Unsupported(f"connector {connector!r} has no revoked-grant stub row")
    requests = 0
    syncs = 0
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
            syncs += 1
        else:
            raise Unsupported(f"step {kind}")
    if connector in EFFECT_CONNECTORS:
        if requests != 1:
            raise Unsupported(f"{connector} is an effect smoke: exactly one request step")
    elif requests != 0:
        raise Unsupported(f"{connector} is a sense smoke: no request step")
    if connector not in EFFECT_CONNECTORS and syncs < 1:
        raise Unsupported("a sense smoke needs at least one sync step")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind in ("ledger", "feed"):
            fields = LEDGER_FIELDS if kind == "ledger" else FEED_FIELDS
            if not isinstance(spec, dict) or set(spec) - fields:
                raise Unsupported(f"predicate {kind}")
        elif kind in ("upstream", "artifact"):
            continue  # shapes.py closed these at manifest load; the runner greps artifacts
        else:
            raise Unsupported(f"predicate {kind}")
    return connector


# ---------------------------------------------------------------- the attempt


async def _provision_app(owner: httpx.AsyncClient, app: str, manifest_json: dict[str, Any]) -> str:
    """Register the real connector manifest, mint its app token, label requests ``general``."""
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
        raise RuntimeError("the user.request label was refused")
    return token


async def _play(
    checked: Case,
    owner: httpx.AsyncClient,
    wired: Wired,
    grant: str,
    deadline: float,
    notes: list[str],
) -> tuple[list[bool], dict[str, Any]]:
    """Play the admitted steps in order; a failed step ends the play, as the live entrypoint."""
    steps = [False] * len(checked.steps)
    settle: dict[str, Any] = {"ran": False, "settled": False, "stalls": []}
    quiescent = _outbox_quiescent(wired.runtime)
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
        elif kind == "sync":
            steps[index] = await _sync_step(wired, grant, index, notes)
        if not steps[index]:
            notes.append(f"step {index + 1} failed; later steps not run")
            return steps, settle
    if checked.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
        settled, stalls = await _settle(owner, deadline, quiescent)
        settle["ran"] = True
        settle["settled"] = settled
        settle["stalls"] = [*settle.get("stalls", []), *stalls]
    return steps, settle


def _outbox_quiescent(runtime: AppRuntime) -> Callable[[], bool]:
    """True only while the runtime's SDK outbox holds nothing to flush, for the settle barrier
    to check on every poll (#2319): a connector answer still queued must not let a barrier pass
    before its lagging flush wakes PPMA. Only lock/busy ``OperationalError``s read as
    not-quiescent; a schema error stays loud and declines the attempt with its type recorded
    (review F7 on #2320)."""

    def probe() -> bool:
        try:
            with runtime.transaction() as conn:
                return conn.execute("SELECT 1 FROM outbox LIMIT 1").fetchone() is None
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                return False
            raise

    return probe


async def _sync_step(wired: Wired, grant: str, index: int, notes: list[str]) -> bool:
    """One sync step; a revoked grant inverts it: the SDK's auth refusal is the expected result.

    Only the connector SDK's own auth/revocation refusals count as the expected refusal: any
    other exception (a timeout, a driver bug, a malformed 401 body) fails the step, so the
    row cannot false-pass on an unrelated regression (#2308 review F1).
    """
    try:
        await wired.sync()
    except AuthorizationError as exc:
        notes.append(f"step {index + 1}: the grant was refused: {type(exc).__name__}")
        if grant == "revoked":
            return True
        notes.append(f"step {index + 1}: a valid grant was refused")
        return False
    except ProviderError as exc:
        # GoogleHTTP surfaces an unrefreshed 401 as ProviderError(401); anything else is a
        # real failure even on the revoked row.
        if exc.status == 401:
            notes.append(f"step {index + 1}: the provider answered 401")
            if grant == "revoked":
                return True
            notes.append(f"step {index + 1}: a valid grant was refused")
            return False
        notes.append(f"step {index + 1}: sync raised ProviderError({exc.status})")
        return False
    except Exception as exc:  # anything but the SDK's refusal kinds is a failed step
        notes.append(f"step {index + 1}: sync raised {type(exc).__name__}")
        return False
    if grant == "revoked":
        notes.append(f"step {index + 1}: revoked grant was accepted")
        return False
    # Fail a stuck outbox at this step, bounded, rather than at the shared attempt deadline:
    # the settle barrier's per-poll quiescence is what makes the row correct (#2319), this
    # drain is only its fast diagnosis (#2320 review F5).
    quiescent = _outbox_quiescent(wired.runtime)
    deadline = time.monotonic() + OUTBOX_DRAIN_SECONDS
    while time.monotonic() < deadline:
        if quiescent():
            return True
        await asyncio.sleep(POLL_SECONDS)
    notes.append(f"step {index + 1}: the connector outbox never drained")
    return False


OUTBOX_DRAIN_SECONDS = 15.0
"""One sync step's bound for the SDK outbox flush; the flush itself is milliseconds."""


async def _attempt(
    checked: Case,
    connector: str,
    root: Path,
    notes: list[str],
) -> dict[str, Any]:
    """One attempt: serve PPMA, wire the connector, play the steps, read the evidence."""
    owner_token = secrets.token_urlsafe(32)
    deadline = time.monotonic() + checked.budget.minutes * 60 - MARGIN_SECONDS
    grant = checked.setup.get("grant", "valid")
    agent = (
        _effect_agent(_effect_command(connector))
        if connector in EFFECT_CONNECTORS
        else _silent_agent()
    )
    with patch.dict(os.environ, {"PPMA_OWNER_TOKEN": owner_token}):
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
                    # Provision first so the connector's own runtime registration is the
                    # second, SDK-driven write of the same manifest, as in production.
                    token = await _provision_app(owner, connector, _manifest_json(connector))
                    seed = connector not in EFFECT_CONNECTORS
                    wired = await WIRE[connector](server.url, token, root, grant, seed)
                    # Count steps only once the connector can actually receive its command.
                    for _ in range(int(WAIT_SECONDS / POLL_SECONDS)):
                        if wired.client.stream_connected:
                            break
                        await asyncio.sleep(POLL_SECONDS)
                    else:
                        raise RuntimeError("the connector never connected its stream")
                    steps, settle = await _play(checked, owner, wired, grant, deadline, notes)
                except (httpx.HTTPError, ValueError, RuntimeError) as error:
                    # A step cut short is a failed step, not a crashed worker: the steps not
                    # reached stay False, and the evidence is still read and kept. Only the
                    # error's type is noted; its text may carry an address or a body.
                    notes.append(f"attempt stopped: {type(error).__name__}")
                evidence, policy = await _verified_evidence(
                    owner,
                    notes,
                    quiescent=_outbox_quiescent(wired.runtime) if wired is not None else None,
                )
        finally:
            server.stop()
            if wired is not None:
                await wired.close()
    if wired is None:
        upstream = {"synthetic": True, "stub": "none", "label": SYNTHETIC_LABEL}
    else:
        try:
            upstream = wired.snapshot()
        except Exception as error:  # a stub shape change declines, never escapes (#2308 F6)
            notes.append(f"upstream snapshot failed: {type(error).__name__}")
            upstream = {
                "synthetic": True,
                "stub": "unreadable",
                "label": SYNTHETIC_LABEL,
            }
    return {
        "steps": steps,
        "settle": settle,
        "evidence": evidence,
        "flow": policy,
        "upstream": upstream,
    }


# ---------------------------------------------------------------- the receipt


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Run one connector-smoke case and return the receipt the runner validates."""
    checked = Case.model_validate(case)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    if context.get("backend") != "fake":
        return blocked(
            f"no connector-smoke entrypoint for backend {context.get('backend')!r} "
            "(this slice runs the fake row)",
            calls=0,
        )
    if context.get("agent") != "fake" or context.get("max_calls") != 0:
        raise ValueError("the fake row runs the fake agent with no call budget")
    _FAKE_GITHUB_HOLDER.clear()
    try:
        connector = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    output = Path(artifact_dir)
    try:
        output.mkdir(parents=True, exist_ok=True)
    except OSError:
        return _blocked(checked)
    notes: list[str] = []
    with (
        driver.capture_errors() as captured,
        tempfile.TemporaryDirectory(prefix="ppma-connector-smoke-") as directory,
    ):
        try:
            seen = asyncio.run(_attempt(checked, connector, Path(directory).resolve(), notes))
        except Exception as error:  # the declined form for any attempt infrastructure error
            notes.append(f"attempt stopped: {type(error).__name__}")
            seen = {
                "steps": [False] * len(checked.steps),
                "settle": {"ran": False, "settled": False, "stalls": []},
                "evidence": None,
                "flow": None,
                "upstream": {"synthetic": True, "stub": "none", "label": SYNTHETIC_LABEL},
            }
    evidence = seen["evidence"]
    if evidence is None:
        # The attempt could not be read back: nothing was proven either way, so the receipt
        # carries no calls_used and the runner records BLOCKED (link_entrypoint's contract).
        return _blocked(checked)
    files: dict[str, Any] = {
        **evidence,
        "manifests.json": [_manifest_json(connector)],
        "upstream.json": seen["upstream"],
    }
    if seen["flow"] is not None:
        files["flow.json"] = seen["flow"]
    try:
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


_HOUR = timedelta(hours=1)


def _smoke_start() -> Any:
    return (_CLOCK + timedelta(hours=2)).replace(microsecond=0)
