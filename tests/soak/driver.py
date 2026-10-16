"""The soak driver: play the scenario on a demo-profile app and observe it (#330).

``play`` runs one night against an app built by ``ppma.bootstrap.build("demo", ...)``:

1. start the stand-in apps (one ``/stream`` reader each) and register their manifests;
2. post the history, one import session per app, and settle;
3. move the clock to the operations' instant, post the three operations **in parallel**, settle;
4. move the clock to Saturday evening and settle;
5. read the ledger, ``/_demo/status`` and ``/_demo/clock``.

The driver never branches on what PPMA answers. *Settling* is the drain barrier
(``POST /_demo/drain``) after every stand-in has delivered its outcomes, repeated until the take
is idle and the ledger stops growing. While it waits, the driver watches for a **stall**: the
take not idle and neither the status nor the ledger moving for ``stall_seconds``; a phase whose
stall lasts twice that is given up. Any failure of the driver itself (a stream that never opens,
a diagnostic route that errors) becomes a ``problems`` line and the night is still reported.
Everything it saw is returned as an ``Observation``; ``checks`` and ``metrics`` judge it, the
driver does not.
"""

import asyncio
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, cast

from tests.api import helpers
from tests.soak import scenario
from tests.soak.apps import HEADERS, StandInApp, post

logger = logging.getLogger(__name__)

POLL_S = 0.25
CLIENT_MARGIN_S = 60.0
"""How much longer than a route's own timeout the driver waits for its answer before giving up."""


@dataclass
class Observation:
    """What one soak night saw; the input of ``checks`` and ``metrics``."""

    ledger: list[dict[str, Any]] = field(default_factory=list)
    status: dict[str, Any] = field(default_factory=dict)
    clock: dict[str, Any] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    """ERROR (and above) log lines from any logger while the night ran."""
    stalls: list[dict[str, Any]] = field(default_factory=list)
    """Each wait that saw no progress for ``stall_seconds``: phase, state, waiting_for."""
    problems: list[str] = field(default_factory=list)
    """Driver-side failures: a rejected post, a drain that timed out, a phase that never settled."""
    phases: dict[str, float] = field(default_factory=dict)
    """Wall seconds per phase."""


class _Errors(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.name} {record.levelname}: {record.getMessage()}")


@contextmanager
def _capture_errors() -> Iterator[_Errors]:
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
    # A clock move or a drain answers once the work it waits for is done: minutes on a live
    # agent, so no bound on the response start here (each route has its own timeout).
    return await helpers.request(
        app, "POST", path, headers=HEADERS, body=helpers.json_body(body), start_timeout=None
    )


async def ledger(app: Any) -> list[dict[str, Any]]:
    """Every ledger entry of the soak space, oldest first."""
    entries: list[dict[str, Any]] = []
    after = 0
    while True:
        page = await _get(app, f"/_demo/ledger?space={scenario.SPACE}&after={after}&limit=10000")
        entries.extend(page["entries"])
        if not page["entries"] or page["entries"][-1]["cursor"] >= page["head"]:
            return entries
        after = page["entries"][-1]["cursor"]


async def status(app: Any) -> dict[str, Any]:
    """``/_demo/status`` of the soak space."""
    return await _get(app, f"/_demo/status?space={scenario.SPACE}")


class Night:
    """One soak night on one app; see the module docstring."""

    def __init__(
        self, app: Any, *, stall_seconds: float, phase_timeout: float, drain_timeout: float
    ) -> None:
        self._app = app
        self._stall = stall_seconds
        self._phase_timeout = phase_timeout
        self._drain_timeout = drain_timeout
        self.apps = {name: StandInApp(name) for name in scenario.APPS}
        self.seen = Observation()

    async def _deliver(self) -> None:
        """Wait until no stand-in has an outcome on the wire."""
        while any(stand_in.in_flight for stand_in in self.apps.values()):
            await asyncio.sleep(0.02)

    async def settle(self, phase: str) -> None:
        """Drain until the take is idle and the ledger stops growing; record stalls."""
        loop = asyncio.get_running_loop()
        started = loop.time()
        last_progress = started
        last_marks: tuple[Any, ...] = ()
        stalled = False
        while True:
            await self._deliver()
            drained = await self._bounded(
                phase,
                "/_demo/drain",
                {"timeout": self._drain_timeout},
                self._drain_timeout + CLIENT_MARGIN_S,
            )
            if drained is None:  # the route never answered: recorded, give the phase up
                return
            if drained.status != 200:
                self.seen.problems.append(f"{phase}: /_demo/drain answered {drained.status}")
            await self._deliver()
            now_status = await status(self._app)
            head = (await _get(self._app, f"/_demo/ledger?space={scenario.SPACE}&limit=1"))["head"]
            marks = (head, now_status.get("head"), now_status.get("state"))
            idle = now_status.get("state") == "idle"
            if idle and marks == last_marks:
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
        response = await post(self._app, *messages)
        if response.status != 202:
            self.seen.problems.append(
                f"{phase}: POST /messages answered {response.status}: {response.body[:200]!r}"
            )

    async def _bounded(
        self, phase: str, path: str, body: Any, bound: float
    ) -> helpers.Response | None:
        """``POST path``, bounded; ``None`` (and a problem line) if it never answers."""
        try:
            return await asyncio.wait_for(_post_json(self._app, path, body), timeout=bound)
        except TimeoutError:
            self.seen.problems.append(f"{phase}: POST {path} did not answer in {bound:g}s")
            return None

    async def _move(self, phase: str, now: str) -> None:
        response = await self._bounded(
            phase, "/_demo/clock", {"now": now}, self._phase_timeout + CLIENT_MARGIN_S
        )
        if response is not None and response.status != 200:
            self.seen.problems.append(f"{phase}: clock move to {now} answered {response.status}")

    async def _phase(self, name: str, *steps: Any) -> None:
        started = time.monotonic()
        for step in steps:
            await step
        await self.settle(name)
        self.seen.phases[name] = round(time.monotonic() - started, 2)
        logger.info("soak: %s settled in %.1fs", name, self.seen.phases[name])

    async def run(self) -> Observation:
        """Play the scenario; see the module docstring. A driver failure is a ``problems`` line."""
        readers = [asyncio.create_task(stand_in.run(self._app)) for stand_in in self.apps.values()]
        try:
            await self._play()
        except Exception as exc:  # the night is still reported, with the failure in it
            logger.warning("soak: the driver stopped: %r", exc)
            self.seen.problems.append(f"driver stopped: {exc!r}")
        finally:
            for reader in readers:
                reader.cancel()
            ended = await asyncio.gather(*readers, return_exceptions=True)
            for name, result in zip(self.apps, ended, strict=True):
                if isinstance(result, Exception):  # a stand-in that died, not one we cancelled
                    self.seen.problems.append(f"{name}: stream reader failed: {result!r}")
        for stand_in in self.apps.values():
            self.seen.problems.extend(stand_in.problems)
        for name, read in (("ledger", ledger), ("status", status)):
            try:
                setattr(self.seen, name, await read(self._app))
            except Exception as exc:
                self.seen.problems.append(f"could not read the {name}: {exc!r}")
        try:
            self.seen.clock = await _get(self._app, "/_demo/clock")
        except Exception as exc:
            self.seen.problems.append(f"could not read the clock: {exc!r}")
        return self.seen

    async def _play(self) -> None:
        """The phases: stand-ins up, manifests, history, operations, clock moves."""
        for stand_in in self.apps.values():
            try:
                await asyncio.wait_for(stand_in.connected.wait(), timeout=10)
            except TimeoutError:
                self.seen.problems.append(f"{stand_in.name}: /stream did not open in 10s")
        for manifest in scenario.MANIFESTS:
            response = await helpers.request(
                self._app,
                "PUT",
                f"/v0/apps/{manifest.app}/manifest",
                headers=HEADERS,
                body=helpers.json_body(manifest),
            )
            if response.status != 200:
                self.seen.problems.append(f"manifest {manifest.app}: {response.status}")
        await self._phase(
            "history", *(self._post("history", *item.messages) for item in scenario.HISTORY)
        )
        first, *later = scenario.CLOCK_MOVES
        await self._move("operations", first)
        await self._phase(
            "operations",
            asyncio.gather(*(self._post("operations", message) for message in scenario.OPERATIONS)),
        )
        for index, move in enumerate(later, start=1):
            await self._phase(f"clock-{index}", self._move(f"clock-{index}", move))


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
    with _capture_errors() as errors:
        seen = await night.run()
    seen.errors = list(errors.lines)
    return seen
