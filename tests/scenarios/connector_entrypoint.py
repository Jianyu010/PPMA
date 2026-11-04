"""Run a connector-calendar case through the real connector and its stub upstream (#2050, M6).

One attempt is one fresh PPMA on the default path (SQLite in a temporary data dir, strict auth,
the fake agent, zero model calls) served on loopback, plus the real ``ppma_gcal`` connector
running in-process against the ``FakeCalendar`` stub upstream (``ppma_conformance.fake_calendar``,
transport-injected like ``connectors/gcal/tests`` does it — no provider credential or network).
The owner provisions the app exactly as ``conformance ... test_calendar_connector`` provisions its
driver: ``PUT /v0/apps/gcal/manifest`` with the connector's real manifest, a minted app token, and
the ``user.request`` flow label set to ``general`` so the rule-13 check runs and passes. The
connector's own SDK runtime then registers, reads its stream and answers commands; the case's one
``request`` step makes the scripted fake engine issue exactly one ``gcal.add_block``, which the
connector executes against the stub upstream. A ``sync`` step is the offline equivalent of the
upstream webhook notification.

What a case may declare is deliberately narrow and refused before anything is built
(:func:`_admit`): ``setup.connector`` is ``gcal`` (the only family this slice wires) with an
optional ``grant`` (``valid``, or ``revoked`` for a provider that now answers ``401``); steps are
one ``request``, ``wait: settled`` and ``sync: true``; predicates are ``ledger``/``feed`` (read
off ``/_local`` like the live entrypoint), ``upstream`` (the stub upstream's counted provider
calls or stored records, so a case proves an effect landed — or did not land — upstream) and
``artifact`` greps of the attempt directory, e.g. the no-token-leak check. The four §7.3 evidence
files, the published flow policy as ``flow.json``, the connector manifest as ``manifests.json``
and the upstream snapshot as ``upstream.json`` are written before the predicates are evaluated;
an attempt whose evidence cannot be read or written returns the declined form, so it is BLOCKED,
never scored. Every ``wait: settled`` barrier holds the connector's SDK outbox empty *on the
same poll* that finds PPMA idle with a still ledger head: an answer still queued in the
outbox must not let the barrier pass, because its lagging flush would wake PPMA after the
evidence snapshot on a loaded runner (#2319). Every attempt ends in a settle barrier whose
stalls and give-up are recorded in
``log.txt`` the way ``link_entrypoint`` records them, so ``case_checks`` decides ``settles`` and
``no_errors`` from it (#1287).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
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
from ppma_gcal import CalendarConnector
from ppma_gcal.api import CalendarAPI
from ppma_gcal.models import manifest as gcal_manifest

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
APP = "gcal"
BLOCK_TITLE = "Scenario connector block"
POLL_SECONDS = 0.1
STABLE_POLLS = 3
WAIT_SECONDS = 60.0
MARGIN_SECONDS = 20.0
ASK_SECONDS = 120.0
"""The engine's default bound for one ask; a stall window floor, as in link_entrypoint (#564)."""
CLOCK_START = datetime(2026, 10, 17, 12, tzinfo=UTC)
"""A fixed SDK clock, as the connector's own tests use one: instants stay deterministic."""
SETUP_KEYS = frozenset({"connector", "grant"})
GRANTS = frozenset({"valid", "revoked"})
REVOKED_TOKEN = "offline-revoked-token"


class Unsupported(ValueError):
    """A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run."""


# ---------------------------------------------------------------- admission


def _admit(case: Case) -> None:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if extra := set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(extra)}")
    if case.setup.get("connector", APP) != APP:
        raise Unsupported(f"connector {case.setup.get('connector')!r} (this slice runs {APP})")
    if case.setup.get("grant", "valid") not in GRANTS:
        raise Unsupported("grant must be valid or revoked")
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
        else:
            raise Unsupported(f"step {kind}")
    if requests != 1:
        raise Unsupported("exactly one request step")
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


# ---------------------------------------------------------------- the fake engine


def _agent() -> FakeAgent:
    """One scripted fake engine: the case's single request earns exactly one ``gcal.add_block``."""
    stage = 0

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal stage
        if stage == 1:
            stage = 2
            return v0.decide(
                [
                    v0.notify(
                        [],
                        target="inbox",
                        title="Calendar request",
                        body="Your calendar request is being handled.",
                    )
                ],
                silence=None,
            )
        if stage != 0:
            return v0.SILENT_DECIDE
        stage = 1
        start = (datetime.now(UTC) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        return v0.decide(
            [
                {
                    "target": APP,
                    "type": "gcal.add_block",
                    "about": [],
                    "args": {
                        "title": BLOCK_TITLE,
                        "start": start.isoformat(),
                        "end": (start + timedelta(hours=1)).isoformat(),
                    },
                    "confidence": 0.9,
                    "reason": "The request asked for one calendar block.",
                }
            ],
            silence=None,
        )

    def record(request: AskRequest) -> dict[str, Any]:
        event = block_value(request, "EVENT")
        payload = event.get("payload", {}) if isinstance(event, dict) else {}
        text = payload.get("title") if isinstance(payload, dict) else None
        return {
            "category": "fact",
            "text": text or "Connector observation.",
            "data": {},
            "asserted": False,
        }

    def extract(request: AskRequest) -> dict[str, Any]:
        return {"records": [record(request)], "other_categories": []}

    return FakeAgent({"command.decide": decide, "ingest.extract": extract})


class _ValidTokens:
    async def token(self, *, force: bool = False) -> str:
        return FAKE_TOKEN


class _RevokedTokens:
    """A grant the provider now refuses with ``401``, like the connector's own tests inject."""

    async def token(self, *, force: bool = False) -> str:
        return REVOKED_TOKEN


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


def _outbox_quiescence(connector: CalendarConnector) -> Callable[[], bool]:
    """A quiescence probe: True only while the connector's SDK outbox holds nothing to flush.

    A transient read failure (a locked or busy connector DB) reads as not-quiescent — the
    settle deadline bounds the wait — and never raises into the barrier (#2319 review F2).
    Only lock/busy ``OperationalError``s are swallowed: a schema error (a renamed outbox
    table, a wrong store) stays loud and surfaces as the declined receipt with its type
    recorded, instead of masquerading as an always-busy outbox (review F7).
    """

    def probe() -> bool:
        try:
            with connector.runtime.transaction() as conn:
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


async def _provision(owner: httpx.AsyncClient) -> str:
    """Register the real connector manifest, mint its app token, label requests ``general``.

    The recipe ``conformance ... test_calendar_connector`` uses for its driver app; the connector
    then registers and streams with the minted token by itself.
    """
    manifest = gcal_manifest().model_dump(mode="json")
    put = await owner.put(f"/v0/apps/{APP}/manifest", json=manifest)
    if put.status_code != 200:
        raise RuntimeError(f"the {APP} manifest was refused: {put.status_code}")
    issued = await owner.post(f"/v0/apps/{APP}/token", json={})
    if issued.status_code != 200:
        raise RuntimeError(f"the {APP} app token was refused: {issued.status_code}")
    token = issued.json().get("token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("the app token answer carried no token")
    labelled = await owner.put(
        f"/v0/spaces/{SPACE}/flow/labels/user.request", json={"sensitivity": "general"}
    )
    if labelled.status_code != 200:
        raise RuntimeError(f"the user.request label was refused: {labelled.status_code}")
    return token


async def _play(
    checked: Case,
    owner: httpx.AsyncClient,
    connector: CalendarConnector,
    deadline: float,
    steps: list[bool],
    settle: dict[str, Any],
    notes: list[str],
) -> None:
    """Play the admitted steps in order; a failed step ends the play, as the live entrypoint."""
    quiescent = _outbox_quiescence(connector)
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
            try:
                await connector.sync()
                steps[index] = True
            except (ProviderError, IncompleteSync, AuthorizationError) as exc:
                notes.append(f"step {index + 1}: sync raised {type(exc).__name__}")
                steps[index] = False
        if not steps[index]:
            notes.append(f"step {index + 1} failed; later steps not run")
            return
    if checked.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
        settled, stalls = await _settle(owner, deadline, quiescent)
        settle["ran"] = True
        settle["settled"] = settled
        settle["stalls"] = [*settle.get("stalls", []), *stalls]


async def _attempt(checked: Case, root: Path, notes: list[str]) -> dict[str, Any]:
    """One attempt: serve PPMA, wire the connector, play the steps, read the evidence."""
    owner_token = secrets.token_urlsafe(32)
    deadline = time.monotonic() + checked.budget.minutes * 60 - MARGIN_SECONDS
    with patch.dict(os.environ, {"PPMA_OWNER_TOKEN": owner_token}):
        app = build(
            "default",
            data_dir=root / "ppma",
            agent_instance=_agent(),
            auth="strict",
            # The case's data is synthetic: the engine may see every label (ADR-0033).
            agent_clear=("health", "financial", "personal"),
            # Keep the fake attempts bounded and expose the cap case_checks reads.
            max_calls=checked.budget.calls,
        )
        server = _Server(app)
        upstream = FakeCalendar()
        steps = [False] * len(checked.steps)
        settle: dict[str, Any] = {"ran": False, "settled": False, "stalls": []}
        running: asyncio.Task[None] | None = None
        runtime: AppRuntime | None = None
        client: ContractClient | None = None
        evidence: dict[str, Any] | None = None
        policy: dict[str, Any] | None = None
        try:
            async with httpx.AsyncClient(
                base_url=server.url,
                headers={"Authorization": f"Bearer {owner_token}"},
                trust_env=False,
                timeout=10,
            ) as owner:
                try:
                    token = await _provision(owner)
                    client = ContractClient(
                        server.url, token, space=SPACE, app=APP, trust_env=False
                    )
                    runtime = AppRuntime(
                        gcal_manifest(), client, root / f"{APP}.sqlite", ManualClock(CLOCK_START)
                    )
                    connector = CalendarConnector(
                        runtime,
                        CalendarAPI(
                            GoogleHTTP(
                                "https://www.googleapis.com/calendar/v3",
                                _RevokedTokens()
                                if checked.setup.get("grant", "valid") == "revoked"
                                else _ValidTokens(),
                                api_path="/calendar/v3",
                                transport=httpx.MockTransport(upstream.respond),
                            )
                        ),
                        clock=ManualClock(CLOCK_START),
                    )
                    running = asyncio.create_task(runtime.run(), name="connector-runtime")
                    # Count steps only once the connector can actually receive its command.
                    for _ in range(int(WAIT_SECONDS / POLL_SECONDS)):
                        if client.stream_connected:
                            break
                        await asyncio.sleep(POLL_SECONDS)
                    else:
                        raise RuntimeError("the connector never connected its stream")
                    await _play(checked, owner, connector, deadline, steps, settle, notes)
                except (httpx.HTTPError, ValueError, RuntimeError, sqlite3.Error) as error:
                    # A step cut short is a failed step, not a crashed worker: the steps not
                    # reached stay False, and the evidence is still read and kept. Only the
                    # error's type is noted; its text may carry an address or a body.
                    notes.append(f"attempt stopped: {type(error).__name__}")
                evidence = await _evidence(owner)
                policy = await _flow(owner)
        finally:
            if running is not None:
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
            server.stop()
            if runtime is not None:
                runtime.close()
            if client is not None:
                await client.aclose()
    state = {
        "requests": [[method, path] for method, path in upstream.requests],
        "records": upstream.records,
    }
    return {
        "steps": steps,
        "settle": settle,
        "evidence": evidence,
        "flow": policy,
        "upstream": state,
    }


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
    try:
        _admit(checked)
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
        tempfile.TemporaryDirectory(prefix="ppma-connector-case-") as directory,
    ):
        try:
            seen = asyncio.run(_attempt(checked, Path(directory).resolve(), notes))
        except (OSError, RuntimeError, httpx.HTTPError):
            return _blocked(checked)
    evidence = seen["evidence"]
    if evidence is None:
        # The attempt could not be read back: nothing was proven either way, so the receipt
        # carries no calls_used and the runner records BLOCKED (link_entrypoint's contract).
        return _blocked(checked)
    files: dict[str, Any] = {
        **evidence,
        "manifests.json": [gcal_manifest().model_dump(mode="json")],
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
