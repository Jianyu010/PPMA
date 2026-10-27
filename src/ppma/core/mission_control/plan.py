"""One authorized mission mutation, published atomically by ``ppma.core.commit`` (§12.2).

Every mission operation the handoff doc lists as "same transaction" — start/resume, install
route, pause, revoke, register input, input processed, control result — is expressed as ONE
:class:`MissionCommit`: the records it writes, the non-mission keys it touches, the keys it
deletes, the sender receipt it records and the durable publish intents (outbox records) it
queues. ``Committer.commit_mission`` renders the plan into one all-or-nothing state commit, so a
crash can never leave a half-authorized record: either the authorization, its receipt and its
publication intent are all durable, or none of them is.

The plan is pure data: no storage, no clock, no I/O, and no reference to the storage write ports
(AGENTS.md invariant 3 — only ``ppma.core.commit`` imports those).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ppma.common.mission_protocol import CoreToMission, RouteResultPayload, body_digest
from ppma.core.mission_control.models import (
    MissionOutbox,
    MissionReceipt,
    MissionRecord,
    MissionRoute,
    key_of,
)

__all__ = ["MissionCommit", "MissionWrite"]


@dataclass(frozen=True, slots=True)
class MissionWrite:
    """One ``(key, value)`` state change. A ``value`` of ``None`` deletes the key."""

    key: str
    value: Mapping[str, Any] | None


@dataclass(frozen=True, slots=True)
class MissionCommit:
    """The complete, atomic effect of one authorized mission operation.

    ``records`` are mission records written under their own canonical keys (``models.key_of``);
    ``intents`` are the outbox records that make a message durable BEFORE it is sent, so a crash
    after the commit re-sends instead of losing the message; ``receipt`` is the sender receipt the
    idempotency check reads back.

    ``boundary_routes`` names the routes whose ``start_sequence`` must be the ledger boundary this
    SAME commit fixes (handoff §12.3). Setting it makes the commit go through the storage
    authorized-boundary capability, which is the only lawful source of a ``start_sequence``: a
    sequence read in a separate step is not ordered against a concurrent append. A route's
    ``route.result`` message carries the same value, filled from the committed route when the
    delivery layer renders it.
    """

    records: tuple[MissionRecord, ...] = ()
    intents: tuple[MissionOutbox, ...] = ()
    receipt: MissionReceipt | None = None
    extra: tuple[MissionWrite, ...] = ()
    deletes: tuple[str, ...] = ()
    boundary_routes: tuple[str, ...] = ()
    _pinned: tuple[MissionRoute, ...] = field(default=(), repr=False, compare=False)

    def __post_init__(self) -> None:
        """Reject a plan that is internally inconsistent before anything is committed."""
        empty = not (
            self.records or self.intents or self.extra or self.deletes or self.receipt is not None
        )
        if empty:
            raise ValueError("a mission commit needs at least one write or delete")
        wanted = set(self.boundary_routes)
        if len(wanted) != len(self.boundary_routes):
            raise ValueError("boundary_routes repeats a route id")
        routes = {
            record.route_id: record for record in self.records if isinstance(record, MissionRoute)
        }
        missing = sorted(wanted - set(routes))
        if missing:
            raise ValueError(
                "boundary_routes names routes this plan does not write: " + ", ".join(missing)
            )
        object.__setattr__(
            self, "_pinned", tuple(routes[route_id] for route_id in self.boundary_routes)
        )
        written = [key_of(record) for record in (*self.records, *self.intents)]
        if self.receipt is not None:
            written.append(key_of(self.receipt))
        written.extend(write.key for write in self.extra)
        written.extend(self.deletes)
        if len(set(written)) != len(written):
            raise ValueError("a mission commit writes one key twice; its order would matter")

    @property
    def pins_boundary(self) -> bool:
        """Whether this commit must fix the ledger boundary (a route approval)."""
        return bool(self.boundary_routes)

    def writes(self, *, boundary: int | None = None) -> tuple[MissionWrite, ...]:
        """Render the plan into state changes, pinning ``boundary`` into its routes.

        ``boundary`` is required exactly when :attr:`pins_boundary` is set; the caller may only
        pass the value the storage capability fixed inside this same commit.
        """
        if self.pins_boundary != (boundary is not None):
            raise ValueError(
                "a mission commit either pins the ledger boundary or not; "
                f"pins_boundary={self.pins_boundary} but boundary={boundary!r}"
            )
        pinned = {route.route_id: boundary for route in self._pinned}
        rendered: list[MissionWrite] = []
        for record in (*self.records, *self.intents):
            if isinstance(record, MissionRoute) and record.route_id in pinned:
                record = record.model_copy(update={"start_sequence": pinned[record.route_id]})
            if (
                isinstance(record, MissionOutbox)
                and self.pins_boundary
                and "payload" in record.body
            ):
                message = CoreToMission.model_validate(record.body)
                if (
                    isinstance(message.payload, RouteResultPayload)
                    and message.payload.route_id in pinned
                ):
                    message = message.model_copy(
                        update={
                            "payload": message.payload.model_copy(
                                update={"start_sequence": pinned[message.payload.route_id]}
                            )
                        }
                    )
                    record = record.model_copy(
                        update={
                            "body": message.model_dump(mode="json"),
                            "body_hash": body_digest(message),
                        }
                    )
            rendered.append(MissionWrite(key=key_of(record), value=record.model_dump(mode="json")))
        if self.receipt is not None:
            rendered.append(
                MissionWrite(key=key_of(self.receipt), value=self.receipt.model_dump(mode="json"))
            )
        rendered.extend(self.extra)
        rendered.extend(MissionWrite(key=key, value=None) for key in self.deletes)
        return tuple(rendered)
