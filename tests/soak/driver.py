"""The soak driver: play the scenario on the default path and observe it (#330, ADR-0031).

``play`` runs one night against an app built by ``ppma.bootstrap.build("default", ...)`` on a
fresh data directory, through the routes users run (no demo routes, no clock moves):

1. start the stand-in apps (one ``/stream`` reader each) and the stand-in user at the PPMA
   app's feed (``apps.InboxUser``), and register the apps' manifests;
2. import the prepared history as files through ``POST /_local/imports``, and settle;
3. post the three operations **in parallel**, and settle (skipped, with a ``problems`` line, when
   the history already hit the night's call cap, ``--max-calls``);
4. read ``/_local/ledger`` and ``/_local/status``.

The driver never branches on what PPMA answers (the call cap is the harness's own limit). *Settling*
is the settle barrier (``POST /_local/settle``) after every stand-in has delivered its outcomes and
the stand-in user has answered every open inbox question, repeated until PPMA is idle and the
ledger stops growing. While it waits, the driver watches for a
**stall**: the take not idle and neither the status nor the ledger moving for ``stall_seconds``; a
phase whose stall lasts twice that is given up. Any failure of the driver itself (a stream that
never opens, a diagnostic route that errors) becomes a ``problems`` line and the night is still
reported. Everything it saw is returned as an ``Observation``; ``checks`` and ``metrics`` judge it,
the driver does not.

The scenario runner's live entrypoint (``tests/scenarios/live_entrypoint.py``, spec §7.2) plays a
case's own steps on the same ``Night``: its stand-ins, inbox user and manifests come from the
case's ``setup`` (``apps``, ``manifests``, ``user``), and it drives ``session``, ``post``,
``upload`` and ``settle`` itself instead of ``_play``, so the settle barrier, the stall watch and
the error capture are this module's, never a copy.
"""

import asyncio
import json
import logging
import math
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest
from tests.api import helpers
from tests.soak import scenario
from tests.soak.apps import HEADERS, InboxUser, StandInApp, post

logger = logging.getLogger(__name__)

POLL_S = 0.25
CLIENT_MARGIN_S = 60.0
"""How much longer than a route's own timeout the driver waits for its answer before giving up."""


SENSITIVE_LABELS = ("health", "financial", "personal")
"""The labels that need a clearance (ADR-0033)."""

REQUIRED_PHASES = ("history", "operations")
"""The complete synthetic scenario. Evidence is incomplete when either phase is absent."""


@dataclass
class Observation:
    """What one soak night saw; the input of ``checks`` and ``metrics``."""

    ledger: list[dict[str, Any]] = field(default_factory=list)
    status: dict[str, Any] = field(default_factory=dict)
    unsettled: int = 0
    """How many settle barriers gave up (``504``)."""
    errors: list[str] = field(default_factory=list)
    """ERROR (and above) log lines from any logger while the night ran."""
    stalls: list[dict[str, Any]] = field(default_factory=list)
    """Each wait that saw no progress for ``stall_seconds``: phase, state, waiting_for."""
    problems: list[str] = field(default_factory=list)
    """Driver-side failures: a rejected post or upload, a phase that never settled."""
    flow: dict[str, Any] | None = None
    """The flow policy the server published (``GET /v0/spaces/<space>/flow``), when the attempt
    recorded it; ``None`` leaves ``flow_policy`` undecided (#1287)."""
    phases: dict[str, float] = field(default_factory=dict)
    """Wall seconds per phase."""
    ask_wall_seconds: list[float] = field(default_factory=list)
    """Completed physical model asks' wall seconds; no prompts or model text are retained."""
    feed: list[dict[str, Any]] = field(default_factory=list)
    """Delivered replies to a user.request, when the observer recorded them (#2095)."""


def multipart(files: tuple[tuple[str, str, bytes], ...]) -> tuple[bytes, str]:
    """A ``multipart/form-data`` body with one ``file`` part per file, as the PPMA app sends."""
    boundary = uuid.uuid4().hex
    body = b""
    for name, mime, data in files:
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        )
        body += head.encode() + data + b"\r\n"
    return body + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


class _Errors(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.name} {record.levelname}: {record.getMessage()}")


class _Latency(logging.Handler):
    """Capture only timed real model calls from the core telemetry (no response content)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.samples: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.name != "ppma.core.asking":
            return
        line = record.getMessage()
        if "core ask completed" not in line:
            return
        match = re.search(r"\bwall_s=([0-9]+(?:\.[0-9]+)?)", line)
        if match:
            value = float(match.group(1))
            if math.isfinite(value):
                self.samples.append(value)


@contextmanager
def _capture_model_latency() -> Iterator[_Latency]:
    logger = logging.getLogger("ppma.core.asking")
    old_level = logger.level
    handler = _Latency()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        yield handler
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


@contextmanager
def capture_errors() -> Iterator[_Errors]:
    """Record every ERROR (and above) line from any logger while the block runs.

    The driver's own ``errors`` come from here, and so does any other entrypoint that runs PPMA
    in-process and wants the same evidence: one capture, never a copy (#1287).
    """
    handler = _Errors()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        yield handler
    finally:
        root.removeHandler(handler)


async def _get(app: Any, path: str) -> dict[str, Any]:
    response = await helpers.request(app, "GET", path, headers=helpers.AUTH)
    if response.status != 200:
        raise RuntimeError(f"GET {path} answered {response.status}: {response.body[:200]!r}")
    return cast(dict[str, Any], response.json())


async def _post_json(app: Any, path: str, body: Any) -> helpers.Response:
    # A settle answers once the work it waits for is done: minutes on a live agent, so no bound
    # on the response start here (the route has its own timeout).
    return await helpers.request(
        app, "POST", path, headers=HEADERS, body=helpers.json_body(body), start_timeout=None
    )


async def ledger(app: Any) -> list[dict[str, Any]]:
    """Every ledger entry of the soak space, oldest first."""
    entries: list[dict[str, Any]] = []
    after = 0
    while True:
        page = await _get(app, f"/_local/ledger?space={scenario.SPACE}&after={after}&limit=10000")
        entries.extend(page["entries"])
        if not page["entries"] or page["entries"][-1]["cursor"] >= page["head"]:
            return entries
        after = page["entries"][-1]["cursor"]


async def status(app: Any) -> dict[str, Any]:
    """``/_local/status`` of the soak space."""
    return await _get(app, f"/_local/status?space={scenario.SPACE}")


class Night:
    """One soak night on one app; see the module docstring."""

    def __init__(
        self,
        app: Any,
        *,
        stall_seconds: float,
        phase_timeout: float,
        drain_timeout: float,
        apps: Mapping[str, StandInApp] | None = None,
        user: InboxUser | None = None,
        manifests: Sequence[AppManifest] = scenario.MANIFESTS,
    ) -> None:
        self._app = app
        self._stall = stall_seconds
        self._phase_timeout = phase_timeout
        self._drain_timeout = drain_timeout
        self.apps = (
            dict(apps) if apps is not None else {name: StandInApp(name) for name in scenario.APPS}
        )
        self.user = user if user is not None else InboxUser()
        self._manifests = tuple(manifests)
        self.seen = Observation()

    async def _deliver(self) -> None:
        """Answer the inbox's open questions; wait until no stand-in has an outcome on the wire."""
        await self.user.sweep(self._app)
        while self.user.in_flight or any(s.in_flight for s in self.apps.values()):
            await asyncio.sleep(0.02)

    def _quiet(self, now_status: Mapping[str, Any]) -> bool:
        """Idle, or waiting only on inbox questions a ``silent`` user will never answer.

        Such a question stays open until it expires, so for that user it is where PPMA rests."""
        if now_status.get("state") == "idle":
            return True
        waiting = now_status.get("waiting_for")
        return (
            self.user.mode == "silent"
            and now_status.get("state") == "waiting"
            and isinstance(waiting, list)
            and bool(waiting)
            and all(
                isinstance(item, dict)
                and item.get("target") == self.user.name
                and item.get("type") == "ui.ask"
                for item in waiting
            )
        )

    async def settle(self, phase: str) -> None:
        """Settle until PPMA is idle and the ledger stops growing; record stalls."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        last_progress = started
        last_marks: tuple[Any, ...] = ()
        stalled = False
        while True:
            await self._deliver()
            settled = await self._bounded(
                phase,
                f"/_local/settle?space={scenario.SPACE}",
                {"timeout": self._drain_timeout},
                self._drain_timeout + CLIENT_MARGIN_S,
            )
            if settled is None:  # the route never answered: recorded, give the phase up
                return
            if settled.status == 504:
                self.seen.unsettled += 1
            if settled.status != 200:
                self.seen.problems.append(f"{phase}: /_local/settle answered {settled.status}")
            await self._deliver()
            now_status = await status(self._app)
            head = (await _get(self._app, f"/_local/ledger?space={scenario.SPACE}&limit=1"))["head"]
            marks = (head, now_status.get("head"), now_status.get("state"))
            if self._quiet(now_status) and marks == last_marks:
                return
            now = loop.time()
            if marks != last_marks:
                last_marks, last_progress, stalled = marks, now, False
            elif not stalled and now - last_progress >= self._stall:
                stalled = True
                self.seen.stalls.append(
                    {
                        "phase": phase,
                        "state": now_status.get("state"),
                        "waiting_for": now_status.get("waiting_for"),
                        "current": now_status.get("current"),
                        "seconds": round(now - last_progress, 1),
                    }
                )
                logger.warning("soak: %s stalled in state %s", phase, now_status.get("state"))
            if stalled and now - last_progress >= 2 * self._stall:
                self.seen.problems.append(
                    f"{phase}: gave up after {now - last_progress:.0f}s with no progress "
                    f"(state {now_status.get('state')})"
                )
                return
            if now - started >= self._phase_timeout:
                self.seen.problems.append(
                    f"{phase}: not settled after {self._phase_timeout:g}s "
                    f"(state {now_status.get('state')})"
                )
                return
            await asyncio.sleep(POLL_S)

    async def _post(self, phase: str, *messages: Any) -> None:
        await self.post(phase, *messages)

    async def post(self, phase: str, *messages: Message) -> bool:
        """Post one batch; a non-202 is a ``problems`` line and ``False``."""
        response = await post(self._app, *messages)
        if response.status != 202:
            self.seen.problems.append(
                f"{phase}: POST /messages answered {response.status}: {response.body[:200]!r}"
            )
        return response.status == 202

    async def _bounded(
        self, phase: str, path: str, body: Any, bound: float
    ) -> helpers.Response | None:
        """``POST path``, bounded; ``None`` (and a problem line) if it never answers."""
        try:
            return await asyncio.wait_for(_post_json(self._app, path, body), timeout=bound)
        except TimeoutError:
            self.seen.problems.append(f"{phase}: POST {path} did not answer in {bound:g}s")
            return None

    async def _import_history(self, phase: str) -> None:
        """Upload the prepared history files through the PPMA app's import route."""
        await self.upload(phase, scenario.HISTORY_FILES)

    async def upload(self, phase: str, files: tuple[tuple[str, str, bytes], ...]) -> bool:
        """Upload ``files`` through ``POST /_local/imports``; a failure is a ``problems`` line."""
        body, content_type = multipart(files)
        try:
            response = await asyncio.wait_for(
                helpers.request(
                    self._app,
                    "POST",
                    f"/_local/imports?space={scenario.SPACE}",
                    headers={**helpers.AUTH, "content-type": content_type},
                    body=body,
                    start_timeout=None,
                ),
                timeout=CLIENT_MARGIN_S,
            )
        except TimeoutError:
            self.seen.problems.append(f"{phase}: POST /_local/imports did not answer")
            return False
        if response.status != 202:
            self.seen.problems.append(
                f"{phase}: POST /_local/imports answered {response.status}: {response.body[:200]!r}"
            )
        return response.status == 202

    async def _phase(self, name: str, *steps: Any) -> None:
        started = time.monotonic()
        for step in steps:
            await step
        await self.settle(name)
        self.seen.phases[name] = round(time.monotonic() - started, 2)
        logger.info("soak: %s settled in %.1fs", name, self.seen.phases[name])

    async def run(self) -> Observation:
        """Play the scenario; see the module docstring. A driver failure is a ``problems`` line."""
        return await self.session(self._play)

    async def session(self, play: Callable[[], Awaitable[None]]) -> Observation:
        """Run ``play`` with every stand-in and the inbox user reading, then read the ledger and
        the status. A driver failure is a ``problems`` line; the observation is still returned."""
        readers = [asyncio.create_task(stand_in.run(self._app)) for stand_in in self.apps.values()]
        readers.append(asyncio.create_task(self.user.run(self._app)))
        try:
            await play()
        except Exception as exc:  # the night is still reported, with the failure in it
            logger.warning("soak: the driver stopped: %r", exc)
            self.seen.problems.append(f"driver stopped: {exc!r}")
        finally:
            for reader in readers:
                reader.cancel()
            ended = await asyncio.gather(*readers, return_exceptions=True)
            for name, result in zip([*self.apps, self.user.name], ended, strict=True):
                if isinstance(result, Exception):  # a stand-in that died, not one we cancelled
                    self.seen.problems.append(f"{name}: stream reader failed: {result!r}")
        for stand_in in self.apps.values():
            self.seen.problems.extend(stand_in.problems)
        self.seen.problems.extend(self.user.problems)
        for name, read in (("ledger", ledger), ("status", status)):
            try:
                setattr(self.seen, name, await read(self._app))
            except Exception as exc:
                self.seen.problems.append(f"could not read the {name}: {exc!r}")
        return self.seen

    async def _capped(self) -> bool:
        """Whether the night's cap on live model calls refused an ask (``--max-calls``)."""
        cap = ((await status(self._app)).get("inference") or {}).get("cap") or {}
        return bool(cap.get("refused"))

    async def _clear_all(self) -> None:
        """The night's data is synthetic: the owner clears every label for every stand-in, so
        flow policy (ADR-0033) holds nothing and the night measures the rest."""
        for manifest in self._manifests:
            for label in SENSITIVE_LABELS:
                response = await helpers.request(
                    self._app,
                    "PUT",
                    f"/v0/spaces/{scenario.SPACE}/flow/clearances/{label}/{manifest.app}",
                    headers=HEADERS,
                    body=json.dumps({"level": "full"}).encode(),
                )
                if response.status != 200:
                    self.seen.problems.append(
                        f"clearance {label} {manifest.app}: {response.status}"
                    )

    async def _play(self) -> None:
        """The phases: stand-ins up, manifests, the history import, the operations."""
        await self.prepare()
        await self._phase(REQUIRED_PHASES[0], self._import_history(REQUIRED_PHASES[0]))
        if await self._capped():
            self.seen.problems.append("operations skipped: the night's call cap was hit")
            return
        operations = scenario.operations(datetime.now(UTC))
        await self._phase(
            REQUIRED_PHASES[1],
            asyncio.gather(*(self._post("operations", message) for message in operations)),
        )

    async def prepare(self) -> None:
        """Wait for every stand-in's stream, register the manifests and clear every label."""
        for stand_in in self.apps.values():
            try:
                await asyncio.wait_for(stand_in.connected.wait(), timeout=10)
            except TimeoutError:
                self.seen.problems.append(f"{stand_in.name}: /stream did not open in 10s")
        for manifest in self._manifests:
            response = await helpers.request(
                self._app,
                "PUT",
                f"/v0/apps/{manifest.app}/manifest",
                headers=HEADERS,
                body=helpers.json_body(manifest),
            )
            if response.status != 200:
                self.seen.problems.append(f"manifest {manifest.app}: {response.status}")
        await self._clear_all()


async def play(
    app: Any,
    *,
    stall_seconds: float = 600.0,
    phase_timeout: float = 3600.0,
    drain_timeout: float = 1800.0,
) -> Observation:
    """Run one night on ``app`` (inside its lifespan); what it saw, ERROR logs included."""
    night = Night(
        app, stall_seconds=stall_seconds, phase_timeout=phase_timeout, drain_timeout=drain_timeout
    )
    return await observed(night.run)


async def observed(run: Callable[[], Awaitable[Observation]]) -> Observation:
    """``run()``'s observation with every ERROR log line and completed ask's wall time added."""
    with capture_errors() as errors, _capture_model_latency() as latencies:
        seen = await run()
    seen.errors = list(errors.lines)
    seen.ask_wall_seconds = list(latencies.samples)
    return seen
