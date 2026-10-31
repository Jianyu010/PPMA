"""PPMA's local observation routes: ledger, status and settle (outside the north contract; #113).

Served on every profile under ``/_local/`` (the prefix of the GUI's local API,
docs/specs/ppma-app.md §3), for loopback clients only, and for the owner only: the same bearer
token the contract's owner routes take (any token under ``--auth dev``). Observation
routes read only; the explicitly requested event re-read below commits recovery intent.

- ``GET /_local/ledger`` — the ledger tap: what this server committed since it started, as
  rendered entries with per-space ascending cursors (``after``/``limit`` page it).
- ``GET /_local/status`` — the build ``version`` (ADR-0021 Amendment 14), idle / working /
  waiting, the running and recent activities, owed
  commands and dispatches, failed dispatches, when the agent keeps one its call tally, and the
  automatic backup's last run and last good copy (``null`` when backups are off; #461);
  ``flow`` counts the flow policy's rule-13 holds and the engine's refusals (ADR-0033, #437);
  ``calibration`` is how well emitted confidences matched judged outcomes (ADR-0006, #821).
- ``GET /_local/about`` — what Settings → General → About PPMA shows for a bug report (#1314):
  the build ``version`` and ``commit``, the installer's record (channel, ref, commit; ``null``
  for a run from a checkout), the north contract's version, the OS, CPU arch and Python. Names
  and versions only: never a path, a key or a token.
- ``GET /_local/metrics/local-runtime`` — the configured local service's cached CPU/RSS,
  or null without a local binding. Observational only: no OS work or model call in the route.
- ``POST /_local/settle`` — wait until the work accepted so far has settled (lanes empty, no
  running task, no command a listening app still owes an answer to); ``504`` if it has not within
  ``timeout`` seconds. No clock moves: a timer due later is not waited for.
- ``GET /_local/export`` — the owner's readable copy of a space: a versioned zip of JSON and
  files (``docs/specs/export-format.md``; ADR-0035, #462), plaintext.
- ``GET /_local/events/refusals`` — counts of recent, durable engine-clearance failures: how
  many are still missed (eligible for owner-requested re-reading, seven-day lookback, queued
  ones excluded) and how many are already owed a re-read.
- ``POST /_local/events/read-again`` — durably claim every eligible event and queue the
  originals on the background intake lane in bounded waves. Owner-only, never a doorbell resend.
- ``GET /_local/filters`` — the intake filters PPMA set and lifted (ADR-0042): each one's
  pattern, reason, root, and what it held back (counts and the newest held event ids).
- ``POST /_local/filters/{filter_id}/lift`` ``{reread}`` — the owner's *Stop filtering*
  (ADR-0042 Amendment 2, #1149): the Core commits one decision that lifts the filter and reads
  its newest ``reread`` held events again (0 to 50); ``409`` when it is already lifted, ``404``
  when no filter has that id.
- ``POST /_local/deliveries`` — the owner confirms that one completed mission's patch goes to a
  target (``github://owner/name``): PPMA pushes a branch and opens a draft pull request through
  the target adapter, and commits the delivery record (ADR-0049, #1826). The route is owner-only
  and does nothing on its own; ``409`` names the refusal and ``503`` means delivery is not wired.
- ``GET /_local/deliveries`` — the committed deliveries in the space, newest first.
- ``POST /_local/deliveries/{delivery}/promote`` — the owner activates a publication the target
  withheld (a draft PR ready for review), when the target's policy left it pending (#2211);
  ``409`` names the refusal and ``503`` means delivery is not wired.
- ``GET /_local/flow/event-types`` — every event type the registered manifests declare, with its
  declared sensitivity label: what the app's Privacy area offers to relabel (ADR-0033, #433).

These replace the demo profile's ``/_demo/ledger``, ``/_demo/status`` and ``/_demo/drain``
(ADR-0031).
"""

import asyncio
import ipaddress
import platform
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, cast
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.params import Depends
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

import ppma_contracts
from ppma.common import mission_protocol as mission_wire
from ppma.common.version import build_commit, build_version, install_record
from ppma.core.delivery import MAX_BODY_CHARS, MAX_TITLE_CHARS
from ppma.core.filters import MAX_REREAD
from ppma.core.mission_control.models import MissionTask, parse_mission_record
from ppma.core.records import OWNER_SPACE
from ppma.core.views import Views
from ppma.runtime.observe.activity import ActivityBoard
from ppma.runtime.observe.attention import AttentionMetrics
from ppma.runtime.observe.calibration import CalibrationReport
from ppma.runtime.observe.export import EXPORT_VERSION, Exporter
from ppma.runtime.observe.flow import FlowHolds
from ppma.runtime.observe.surface import SurfaceGrowth
from ppma.runtime.observe.tap import LedgerTap
from ppma.runtime.observe.workers import WorkersReport
from ppma.runtime.service import Runtime
from ppma_contracts.ids import new_ulid

WINDOWS_11_BUILD = 22000
"""The first Windows 11 build: Python may still call Windows 11 release ``10`` (#1324)."""

LOCAL_SPACE = OWNER_SPACE
"""The space the PPMA app (the GUI) and its importer use: v0 keeps one living memory per user."""

_CHUNK = 1024 * 1024

SNAPSHOT_READS = 3
"""Reads ``GET /_local/missions`` makes of one task when a concurrent commit moved the space."""

DEFAULT_SETTLE_TIMEOUT = 600.0
"""Wall seconds ``POST /_local/settle`` waits unless the body says otherwise."""


def is_loopback(host: str | None) -> bool:
    """Whether ``host`` (an address, or ``localhost``) is this machine's loopback."""
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped.is_loopback
    return address.is_loopback


def loopback_only(request: Request) -> None:
    """403 unless the request comes from this machine."""
    host = request.client.host if request.client is not None else None
    if not is_loopback(host):
        raise HTTPException(status_code=403, detail="local routes serve loopback clients only")


@dataclass(frozen=True, slots=True)
class LocalState:
    """What the local routes read: the tap, the activity board, the agent's tally (optional),
    the rule-13 hold counts (optional), the exporter (optional: no ``/_local/export`` without
    one), the automatic backup's last result (optional), the durable refusal list (optional;
    ``None``: none) and the current engine trust (optional)."""

    tap: LedgerTap
    activity: ActivityBoard
    inference: Callable[[], Any] | None = None
    flow: FlowHolds | None = None
    exporter: Exporter | None = None
    backup: Callable[[], Any] | None = None
    attention: AttentionMetrics | None = None
    calibration: CalibrationReport | None = None
    surface: SurfaceGrowth | None = None
    refusals: Callable[[str], Awaitable[Sequence[Mapping[str, Any]]]] | None = None
    engines: Callable[[], list[dict[str, Any]]] | None = None
    workers: WorkersReport | None = None
    local_resources: Callable[[], dict[str, Any] | None] | None = None


def _normalize(text: Any) -> str:
    """An engine id compared the way the GUI compares it (``claude-code`` == ``claude_code``)."""
    return str(text or "").replace("-", "_").lower()


def _mark_refusal(item: Mapping[str, Any], engines: list[dict[str, Any]]) -> dict[str, Any]:
    """``item`` with ``blocked`` and ``blocked_labels`` against the current engine trust (#559)."""
    entry = dict(item)
    missing = [str(label) for label in (entry.get("missing") or [])]
    engine = _normalize(entry.get("engine"))
    own = [candidate for candidate in engines if _normalize(candidate.get("engine")) == engine]
    candidates = own or engines
    if not candidates:
        entry["blocked"] = None
        entry["blocked_labels"] = sorted(missing)
        return entry
    blocked_labels = sorted(
        label
        for label in missing
        if any(label not in (candidate.get("cleared") or []) for candidate in candidates)
    )
    entry["blocked"] = bool(blocked_labels)
    entry["blocked_labels"] = blocked_labels
    return entry


async def _flow(local: LocalState, space: str, inference: Any) -> dict[str, Any]:
    """How often the flow policy blocked (ADR-0033, #437): rule-13 holds in ``space`` and the
    engine's refusals by task (``None`` when there is no tally; refusals are not per space).
    ``recent`` is the durable list of refusals (#559), each marked blocked or cleared."""
    refused: dict[str, Any] | None = None
    if isinstance(inference, dict):
        tasks = inference.get("tasks") or {}
        by_task = {
            task: counts["not_cleared"]
            for task, counts in sorted(tasks.items())
            if isinstance(counts, dict) and counts.get("not_cleared")
        }
        total = (inference.get("failures") or {}).get("not_cleared", 0)
        recent: list[dict[str, Any]] = []
        if local.refusals is not None:
            engines = local.engines() if local.engines is not None else []
            recent = [_mark_refusal(item, engines) for item in await local.refusals(space)]
        refused = {"total": total, "tasks": by_task, "recent": recent}
    return {
        "holds": (local.flow or FlowHolds()).snapshot(space),
        "refused": refused,
    }


def _os() -> dict[str, str]:
    """The OS by its everyday name and version: macOS 15.1, Windows 11, Linux (its distribution)."""
    system = platform.system()
    if system == "Darwin":
        return {"name": "macOS", "version": platform.mac_ver()[0] or platform.release()}
    if system == "Linux":
        try:
            pretty = platform.freedesktop_os_release().get("PRETTY_NAME", "")
        except OSError:
            pretty = ""
        return {"name": "Linux", "version": pretty or platform.release()}
    if system == "Windows":
        release = platform.release()
        build = platform.version().rpartition(".")[2]
        if release == "10" and build.isdigit() and int(build) >= WINDOWS_11_BUILD:
            release = "11"
        return {"name": "Windows", "version": release}
    return {"name": system or "unknown", "version": platform.release()}


def about() -> dict[str, Any]:
    """What About PPMA shows: versions, install channel and platform; no path, key or token."""
    return {
        "version": build_version(),
        "commit": build_commit(),
        "install": install_record(),
        "contracts": ppma_contracts.__version__,
        "os": _os(),
        "arch": platform.machine() or None,
        "python": platform.python_version(),
    }


def _local(request: Request) -> LocalState:
    return cast(LocalState, request.app.state.local)


def _runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)


def _now() -> str:
    return datetime.now(UTC).isoformat()


class SettleRequest(BaseModel):
    """Optional wall-seconds bound for a settle."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    timeout: float | None = Field(default=None, gt=0)


class FilterLiftRequest(BaseModel):
    """How many of the filter's newest held events a lift reads again (ADR-0042 point 7)."""

    model_config = ConfigDict(extra="forbid")

    reread: int = Field(default=0, ge=0, le=MAX_REREAD)


class DeliveryConfirmation(BaseModel):
    """The owner's confirmation that one completed mission may be delivered."""

    model_config = ConfigDict(extra="forbid")

    dispatch_id: str = Field(min_length=1, max_length=128)
    target: str = Field(min_length=1, max_length=512)
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    body: str = Field(default="", max_length=MAX_BODY_CHARS)
    update_of: str | None = Field(default=None, min_length=1, max_length=64)


class MissionOwnerControl(BaseModel):
    """Local owner's optimistic-concurrency basis and optional explicit data grant."""

    model_config = ConfigDict(extra="forbid")
    task_revision: int = Field(ge=0)
    owner_epoch: int = Field(ge=0)
    matcher: mission_wire.MissionMatcher | None = None
    expires_at: mission_wire.AwareUtc | None = None
    spec: mission_wire.TaskSpecUpdate | None = None


def local_router(dependencies: Sequence[Depends]) -> APIRouter:
    """The ``/_local`` observation routes behind ``dependencies`` (loopback, then owner auth)."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))

    @router.get("/_local/metrics/local-runtime")
    async def local_runtime_resources(request: Request) -> dict[str, Any]:
        """Cached CPU/RSS only: no OS work, engine probe or model call on this route (#773)."""
        read = _local(request).local_resources
        return {"local_runtime": read() if read is not None else None}

    @router.get("/_local/artifacts/{dispatch_id}/{file_id}")
    async def artifact_download(
        request: Request, dispatch_id: str, file_id: str, space: str = LOCAL_SPACE
    ) -> Response:
        """Download one completed task artifact through the authenticated local owner route."""
        views = cast(Views, request.app.state.views)
        try:
            name, content = await views.artifacts.read(space, dispatch_id, file_id)
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="task artifact is unavailable") from None
        # Always download: even HTML artifacts must not execute in the GUI origin.
        filename = name.replace("\\", "/").rsplit("/", 1)[-1] or "artifact"
        return Response(
            content,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/_local/missions")
    async def missions(request: Request, space: str = LOCAL_SPACE) -> list[dict[str, Any]]:
        """Committed mission snapshots for the authenticated local owner."""
        host = _runtime(request).mission_host
        if host is None:
            return []
        result = []
        for record in await host.state.list(space, prefix="mission_tasks/"):
            try:
                task = parse_mission_record(record.key, record.value)
            except (ValueError, TypeError):
                # Recovery retains unreadable records as blocked; keep other tasks inspectable.
                continue
            if not isinstance(task, MissionTask):
                continue
            for _ in range(SNAPSHOT_READS):
                # Any commit in the space between the read's version checks answers not_ready;
                # the task is still committed, so read it again instead of hiding it (#1608).
                read = await host.core.get_mission_snapshot(space, task.task_id)
                if read.status is not mission_wire.SnapshotReadStatus.NOT_READY:
                    break
                if read.error is None or not read.error.retryable:
                    break
            if read.snapshot is not None:
                result.append(read.snapshot.model_dump(mode="json"))
        return result

    @router.post("/_local/deliveries")
    async def deliver(
        body: DeliveryConfirmation, request: Request, space: str = LOCAL_SPACE
    ) -> dict[str, Any]:
        """The owner confirms a completed mission's delivery; the recorded result is returned."""
        outbound = _runtime(request).outbound
        if outbound is None:
            raise HTTPException(status_code=503, detail="outbound delivery is not wired")
        try:
            record = await outbound.request(
                space,
                body.dispatch_id,
                body.target,
                title=body.title,
                body=body.body,
                update_of=body.update_of,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return record.model_dump(mode="json")

    @router.get("/_local/deliveries")
    async def deliveries(request: Request, space: str = LOCAL_SPACE) -> list[dict[str, Any]]:
        """The committed deliveries in the space, newest first."""
        outbound = _runtime(request).outbound
        if outbound is None:
            return []
        return [record.model_dump(mode="json") for record in await outbound.list(space)]

    @router.post("/_local/deliveries/{delivery}/promote")
    async def promote_delivery(
        delivery: str, request: Request, space: str = LOCAL_SPACE
    ) -> dict[str, Any]:
        """The owner activates a withheld publication the target's policy left pending (#2211)."""
        outbound = _runtime(request).outbound
        if outbound is None:
            raise HTTPException(status_code=503, detail="outbound delivery is not wired")
        try:
            record = await outbound.promote(space, delivery)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return record.model_dump(mode="json")

    @router.post("/_local/missions/{task_id}/control/{operation}")
    async def mission_control(
        task_id: str,
        operation: str,
        body: MissionOwnerControl,
        request: Request,
        space: str = LOCAL_SPACE,
    ) -> dict[str, Any]:
        """The owner commissions a revision/epoch-bound operation; Core decides its legality."""
        if operation not in {"pause", "resume", "revoke", "grant", "update"}:
            raise HTTPException(status_code=404, detail="unknown mission operation")
        host = _runtime(request).mission_host
        if host is None:
            raise HTTPException(status_code=503, detail="Missions is not wired")
        try:
            await host.operation(
                space,
                operation,
                task_id,
                expected_revision=body.task_revision,
                expected_epoch=body.owner_epoch,
                matcher=body.matcher,
                expires_at=body.expires_at,
                spec=body.spec,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        delivery = _runtime(request).mission_delivery
        if delivery is not None:
            delivery.wake()
        read = await host.core.get_mission_snapshot(space, task_id)
        return read.model_dump(mode="json")

    @router.post("/_local/missions/{task_id}/route-request")
    async def mission_route(
        task_id: str,
        body: mission_wire.RouteRequestPayload,
        request: Request,
        space: str = LOCAL_SPACE,
    ) -> dict[str, Any]:
        """Submit an owner's subscription proposal through the same task-scoped gateway."""
        host = _runtime(request).mission_host
        if host is None:
            raise HTTPException(status_code=503, detail="Missions is not wired")
        read = await host.core.get_mission_snapshot(space, task_id)
        if read.snapshot is None:
            raise HTTPException(status_code=404, detail="unknown mission")
        message = mission_wire.MissionToCore(
            message_id=new_ulid(),
            space=space,
            task_id=task_id,
            owner_epoch=read.snapshot.owner_epoch,
            task_revision=read.snapshot.task_revision,
            occurred_at=host.clock(),
            type="route.request",
            payload=body,
        )
        return (await host.gateway.submit(message)).model_dump(mode="json")

    @router.get("/_local/metrics/attention")
    async def attention(
        request: Request,
        space: str = LOCAL_SPACE,
        days: Annotated[int, Query(ge=1, le=366)] = 7,
    ) -> dict[str, Any]:
        """UTC daily attention cohorts from durable records, including empty days (#181).

        Today is partial. Outcome correctness and unwanted interruptions are explicitly
        labelled proxies; zero samples produce null ratios, never perfect scores.
        """
        metrics = _local(request).attention
        if metrics is None:
            raise HTTPException(status_code=404, detail="this server has no attention metrics")
        return await metrics.snapshot(space, days=days)

    @router.get("/_local/surface")
    async def surface(
        request: Request,
        space: str = LOCAL_SPACE,
        days: Annotated[int, Query(ge=1, le=366)] = 7,
    ) -> dict[str, Any]:
        """UTC daily surface size and growth from decision records, including empty days (#953).

        Per day: the last and largest size, entries created and changed (split by resistance
        level), of the entries a model created the share justified with ``new:`` (#697), and the
        trims; ``current`` holds the latest size and the next trim trigger.
        """
        growth = _local(request).surface
        if growth is None:
            raise HTTPException(status_code=404, detail="this server has no surface growth report")
        return await growth.snapshot(space, days=days)

    @router.get("/_local/ledger")
    async def ledger(
        request: Request,
        space: str = LOCAL_SPACE,
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=10000)] = 200,
    ) -> dict[str, Any]:
        """Tap entries of ``space`` with ``cursor > after`` (diagnostic only)."""
        tap = _local(request).tap
        head, entries = tap.snapshot(space, after=after, limit=limit)
        return {
            "space": space,
            "head": head,
            "first": tap.first(space),
            "now": _now(),
            "entries": entries,
        }

    @router.get("/_local/status")
    async def status(request: Request, space: str = LOCAL_SPACE) -> dict[str, Any]:
        """What PPMA is doing in ``space`` right now (idle/working/waiting; diagnostic only)."""
        local = _local(request)
        inference = local.inference() if local.inference is not None else None
        return {
            "space": space,
            "now": _now(),
            "version": build_version(),
            **await local.activity.snapshot(space),
            "inference": inference,
            "flow": await _flow(local, space, inference),
            "backup": local.backup() if local.backup is not None else None,
            "calibration": (
                await local.calibration.snapshot(space) if local.calibration is not None else None
            ),
            "workers": (
                await local.workers.snapshot(space, inference)
                if local.workers is not None
                else None
            ),
        }

    @router.get("/_local/about")
    async def about_ppma() -> dict[str, Any]:
        """The version, install channel and platform, for Settings → About PPMA (#1314).

        Off the event loop: the first call from a checkout runs git (#1324)."""
        return await asyncio.to_thread(about)

    @router.get("/_local/filters")
    async def intake_filters(request: Request, space: str = LOCAL_SPACE) -> dict[str, Any]:
        """The intake filters PPMA set in ``space`` and what each held back (ADR-0042)."""
        return {"space": space, "filters": list(await _runtime(request).intake_filters(space))}

    @router.post("/_local/filters/{filter_id}/lift")
    async def lift_intake_filter(
        request: Request,
        filter_id: str,
        space: str = LOCAL_SPACE,
        body: FilterLiftRequest | None = None,
    ) -> dict[str, Any]:
        """Stop ``filter_id`` on the owner's word, optionally reading its held events again."""
        reread = body.reread if body is not None else 0
        runtime = _runtime(request)
        lifted = await runtime.lift_filter(space, filter_id, reread=reread)
        if lifted is None:
            rows = await runtime.intake_filters(space)
            if any(row["filter_id"] == filter_id for row in rows):
                detail = f"filter {filter_id!r} is already stopped"
                raise HTTPException(status_code=409, detail=detail)
            raise HTTPException(status_code=404, detail=f"no intake filter {filter_id!r}")
        return {"space": space, **lifted}

    @router.get("/_local/events/refusals")
    async def event_refusals(request: Request, space: str = LOCAL_SPACE) -> dict[str, int]:
        """Owner-only counts of clearance-refused app events (#560, #902).

        ``available`` are still missed (eligible, not yet claimed); ``pending`` are claimed and
        owed a re-read but not finished, so the GUI never counts them as missed again.
        """
        runtime = _runtime(request)
        return {
            "available": await runtime.reread_available(space),
            "pending": await runtime.reread_pending(space),
        }

    @router.post("/_local/events/read-again")
    async def read_events_again(request: Request, space: str = LOCAL_SPACE) -> dict[str, int]:
        """Request bounded, durable re-ingestion of refused app events (#560)."""
        return {"queued": await _runtime(request).reread_refused(space)}

    @router.post("/_local/settle")
    async def settle(
        request: Request, space: str = LOCAL_SPACE, body: SettleRequest | None = None
    ) -> dict[str, Any]:
        """Wait until accepted work has settled; ``504`` if it has not in time.

        The caller (a soak driver, a test) has first made its apps deliver what they hold, so
        everything sent is accepted. ``head`` is the tap's head in ``space``; ``issued`` counts the
        commands issued to each app there, so an app can tell none is still on the wire to it.
        """
        bound = body.timeout if body is not None and body.timeout else DEFAULT_SETTLE_TIMEOUT
        if not await _runtime(request).settle(bound):
            raise HTTPException(status_code=504, detail=f"PPMA did not settle within {bound:g} s")
        tap = _local(request).tap
        head, _ = tap.snapshot(space, after=10**12, limit=1)
        return {"space": space, "head": head, "issued": tap.issued(space), "now": _now()}

    @router.get("/_local/export")
    async def export(request: Request, space: str = LOCAL_SPACE) -> StreamingResponse:
        """``space`` as a zip of JSON and files (plaintext; ``docs/specs/export-format.md``).

        The zip is written to an anonymous temporary file first (a consistent snapshot, and a
        failure is a 500 rather than a cut-off download), then streamed.
        """
        exporter = _local(request).exporter
        if exporter is None:
            raise HTTPException(status_code=404, detail="this server has no export")
        spool = await asyncio.to_thread(tempfile.TemporaryFile)
        try:
            manifest = await exporter.write(space, spool)
            await asyncio.to_thread(spool.seek, 0)
        except BaseException:
            spool.close()
            raise

        async def chunks() -> AsyncIterator[bytes]:
            try:
                while chunk := await asyncio.to_thread(spool.read, _CHUNK):
                    yield chunk
            finally:
                spool.close()

        stamp = str(manifest["exported_at"])[:19].replace(":", "").replace("-", "")
        name = f"ppma-export-{stamp}.zip"
        return StreamingResponse(
            chunks(),
            media_type="application/zip",
            headers={
                "Content-Disposition": f'attachment; filename="{name}"',
                "Cache-Control": "no-store",
                "X-PPMA-Export-Version": str(EXPORT_VERSION),
            },
        )

    @router.get("/_local/flow/event-types")
    async def event_types(request: Request) -> list[dict[str, Any]]:
        """The event types of the registered manifests and their declared labels."""
        return await cast(Views, request.app.state.views).event_types()

    return router
