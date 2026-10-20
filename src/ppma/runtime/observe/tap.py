"""Ledger tap: an append-only, diagnostic view of actually committed records (PPMA#54, #113).

The tap is wired by ``bootstrap`` as a ``Committer`` observation callback and stores one rendered
entry per new ledger append or state change; ``GET /_local/ledger`` serves it. It is
**diagnostic, never authoritative**: it reads the commit stream and buffers entries; it holds no
write port and cannot change state. The durable record is the ledger and the skeleton; the tap
covers what this server committed since it started.

Guarantees:

- Append-only: every commit is observed, so intermediate memory updates and retirements are kept,
  never collapsed to the latest state.
- Cursors are per space and strictly ascending, allocated from a server-local
  :class:`CursorPool`; they start again at 1 when the server restarts.
- Repeated polling and concurrent commits cannot duplicate a cursor: allocation is synchronous
  within the single event loop, and a read never allocates.
- Bounded: a space keeps its newest ``limit`` entries (``first`` names the oldest one kept), and
  the id lookups behind them keep the newest ``limit`` ids, so a long-running server does not grow
  without end. ``issued`` counts every command regardless.

The ``timer`` kind describes committed scheduler intents and their lifecycle changes; the
``failure`` kind renders a ``ppma.trigger_failed`` event (a trigger PPMA could not decide).
"""

import copy
from typing import Any

from ppma.core.commit import PPMA_TRIGGER_FAILED
from ppma.core.liveness import STREAM_STATUS
from ppma.core.observations import LedgerObserved, Observation, StateObserved
from ppma.storage.ports.read import JsonObject
from ppma_contracts.envelope import Kind, Message
from ppma_contracts.standard import COMMAND_OUTCOME

_MEMORY = "memory/"
_DECISIONS = "decisions/"
_DISPATCHES = "dispatches/"
_STATEMENTS = "/statements/"
_ENTRIES = "surface/entries/"
_PLANS = "surface/plans/"
_STATEMENT_FIELDS = ("text", "confidence", "origin", "decision_id")

Entry = dict[str, Any]
"""One rendered ledger entry (JSON-serializable)."""


def _bound(seen: dict[str, Any], limit: int) -> None:
    """Drop the oldest keys of an insertion-ordered map beyond ``limit`` (the tap's id lookups)."""
    while len(seen) > limit:
        del seen[next(iter(seen))]


TAP_LIMIT = 10_000
"""Entries a space keeps in the tap; older ones are dropped (``first`` moves on)."""


class CursorPool:
    """Monotonic per-space cursors for one server run."""

    def __init__(self) -> None:
        self._heads: dict[str, int] = {}

    def next(self, space: str) -> int:
        """Allocate and return the next cursor in ``space``."""
        value = self._heads.get(space, 0) + 1
        self._heads[space] = value
        return value

    def head(self, space: str) -> int:
        """The highest cursor allocated in ``space`` (0 if none)."""
        return self._heads.get(space, 0)


class LedgerTap:
    """Renders committed records into diagnostic ledger entries for the PPMA stage (PPMA#54)."""

    def __init__(self, cursors: CursorPool, *, limit: int = TAP_LIMIT) -> None:
        self._cursors = cursors
        self._limit = limit
        self._entries: dict[str, list[Entry]] = {}
        self._issued: dict[str, dict[str, int]] = {}
        self._statements: dict[str, set[tuple[str, str]]] = {}
        self._outcome_ids: dict[str, None] = {}
        self._command_types: dict[str, str] = {}

    # ------------------------------------------------------------------ observe
    def observe(self, observation: Observation) -> None:
        """Record one observation (called by ``epistemic.commit``; never mutates state)."""
        if isinstance(observation, StateObserved):
            self._observe_state(observation)
        else:
            self._observe_ledger(observation)

    def _append(self, space: str, entry: Entry) -> int:
        entry["cursor"] = self._cursors.next(space)
        entries = self._entries.setdefault(space, [])
        entries.append(entry)
        if entry["kind"] == "command":
            counts = self._issued.setdefault(space, {})
            counts[entry["target"]] = counts.get(entry["target"], 0) + 1
        if len(entries) > self._limit:
            del entries[: len(entries) - self._limit]
        return len(entries) - 1

    def _observe_ledger(self, observation: LedgerObserved) -> None:
        message = observation.entry.message
        at = observation.entry.recorded_at.isoformat()
        if message.source.app == "ppma":
            if message.kind is Kind.COMMAND:
                self._observe_command(message, at)
            elif message.type == PPMA_TRIGGER_FAILED:
                self._observe_failure(message, at)
            elif message.type == STREAM_STATUS:
                self._append(message.space, self._event_entry(message, at))
            return
        if message.type == COMMAND_OUTCOME:
            self._observe_outcome(message, at)
        else:
            self._append(message.space, self._event_entry(message, at))

    def _event_entry(self, message: Message, at: str) -> Entry:
        return {
            "at": at,
            "kind": "event",
            "message_id": message.id,
            "type": message.type,
            "source_app": message.source.app,
            "occurred_at": message.occurred_at.isoformat(),
            "payload": dict(message.payload),
        }

    def _observe_command(self, message: Message, at: str) -> None:
        self._command_types[message.id] = message.type
        _bound(self._command_types, self._limit)
        self._append(
            message.space,
            {
                "at": at,
                "kind": "command",
                "command_id": message.id,
                "decision_id": message.decision_id,
                "target": message.target,
                "type": message.type,
                "args": dict(message.payload),
                "confidence": message.confidence,
                "expires_at": message.expires_at.isoformat() if message.expires_at else None,
            },
        )

    def _observe_failure(self, message: Message, at: str) -> None:
        payload = dict(message.payload)
        entry: Entry = {
            "at": at,
            "kind": "failure",
            "message_id": message.id,
            "trigger": payload.get("trigger"),
            "reason": payload.get("reason"),
            "decision_id": payload.get("decision_id"),
        }
        # A repeat of a run of identical failures (#955) says how large the run has grown.
        if "repeats" in payload:
            entry["repeats"] = payload["repeats"]
            entry["since"] = payload.get("since")
        self._append(message.space, entry)

    def _observe_outcome(self, message: Message, at: str) -> None:
        self._outcome_ids[message.id] = None
        _bound(self._outcome_ids, self._limit)
        payload = dict(message.payload)
        command_id = message.causation_id
        entry: Entry = {
            "at": at,
            "kind": "outcome",
            "message_id": message.id,
            "command_id": command_id,
            "command_type": self._command_types.get(command_id or ""),
            "source_app": message.source.app,
            "status": payload.get("status"),
            "path": payload.get("path"),
        }
        if payload.get("result") is not None:
            entry["result"] = payload["result"]
        self._append(message.space, entry)

    def _observe_state(self, observation: StateObserved) -> None:
        for change in observation.changes:
            at = change.updated_at.isoformat()
            if change.key.startswith(_MEMORY):
                self._observe_memory(observation.space, change.key, change.value, at, observation)
            elif change.key.startswith(_ENTRIES):
                self._observe_entry(observation.space, change.key, change.value, at, observation)
            elif change.key.startswith(_PLANS) and change.value is not None:
                self._observe_plan(observation.space, change.key, change.value, at, observation)
            elif change.key.startswith(_DECISIONS):
                self._observe_decision(
                    observation.space, change.key, change.value, at, observation.command_ids
                )
            elif change.key.startswith(_DISPATCHES):
                self._observe_dispatch(observation.space, change.key, change.value, at)
            elif change.key.startswith("scheduler/timers/") and change.value is not None:
                value = change.value
                self._append(
                    observation.space,
                    {
                        "at": at,
                        "kind": "timer",
                        "timer_id": value.get("timer_id"),
                        "name": value.get("payload", {}).get("kind", "scheduled"),
                        "due_at": value.get("due_at"),
                        "status": value.get("status", "pending"),
                        "decision_id": observation.decision_id,
                    },
                )

    def _observe_memory(
        self,
        space: str,
        key: str,
        value: JsonObject | None,
        at: str,
        observation: StateObserved,
    ) -> None:
        view, sep, statement_id = key.removeprefix(_MEMORY).partition(_STATEMENTS)
        if not sep:
            return  # memory/<view>/meta is not a statement
        identity = (view, statement_id)
        seen = self._statements.setdefault(space, set())
        if value is None:
            seen.discard(identity)
            rendered: Entry = {
                "at": at,
                "kind": "memory",
                "view": view,
                "statement_id": statement_id,
                "op": "retired",
            }
            rendered.update(self._statement_fields(space, identity))
            rendered["decision_id"] = observation.decision_id
        else:
            op = "updated" if identity in seen else "added"
            seen.add(identity)
            rendered = {
                "at": at,
                "kind": "memory",
                "view": view,
                "statement_id": statement_id,
                "op": op,
                "text": value.get("text"),
                "confidence": value.get("confidence"),
                "origin": value.get("origin"),
                "decision_id": observation.decision_id,
            }
        self._append(space, rendered)

    def _observe_entry(
        self,
        space: str,
        key: str,
        value: JsonObject | None,
        at: str,
        observation: StateObserved,
    ) -> None:
        """A v0 surface entry renders as an ``about_me`` memory entry (plan §9.2).

        ``op`` is ``added`` on first sight, ``retired`` when the entry's lifecycle says so, else
        ``updated``; the claim's text, the confidence and the origin are shown, never the evidence.
        """
        if value is None:
            return
        statement_id = key.removeprefix(_ENTRIES)
        identity = ("about_me", statement_id)
        seen = self._statements.setdefault(space, set())
        lifecycle = value.get("lifecycle")
        retired = isinstance(lifecycle, dict) and lifecycle.get("state") == "retired"
        op = "retired" if retired else ("updated" if identity in seen else "added")
        if retired:
            seen.discard(identity)
        else:
            seen.add(identity)
        claim = value.get("claim")
        self._append(
            space,
            {
                "at": at,
                "kind": "memory",
                "view": "about_me",
                "statement_id": statement_id,
                "op": op,
                "text": claim.get("text") if isinstance(claim, dict) else None,
                "confidence": value.get("confidence"),
                "origin": value.get("origin"),
                "category": value.get("category"),
                "tier": value.get("tier"),
                "decision_id": observation.decision_id,
            },
        )

    def _observe_plan(
        self,
        space: str,
        key: str,
        value: JsonObject,
        at: str,
        observation: StateObserved,
    ) -> None:
        """A v0 plan renders as a ``plan`` entry: id, version, status, step count."""
        steps = value.get("steps")
        self._append(
            space,
            {
                "at": at,
                "kind": "plan",
                "plan_id": key.removeprefix(_PLANS),
                "version": value.get("version"),
                "status": value.get("status"),
                "steps": len(steps) if isinstance(steps, list) else 0,
                "ends": value.get("ends"),
                "decision_id": observation.decision_id,
            },
        )

    def _statement_fields(self, space: str, identity: tuple[str, str]) -> Entry:
        view, statement_id = identity
        for entry in reversed(self._entries.get(space, [])):
            if (
                entry["kind"] == "memory"
                and entry.get("view") == view
                and entry.get("statement_id") == statement_id
            ):
                return {field: entry[field] for field in _STATEMENT_FIELDS if field in entry}
        return {}

    def _observe_decision(
        self, space: str, key: str, value: JsonObject | None, at: str, command_ids: tuple[str, ...]
    ) -> None:
        if value is None:
            return
        decision_id = key.removeprefix(_DECISIONS)
        entry: Entry = {
            "at": at,
            "kind": "decision",
            "decision_id": decision_id,
            "trigger": self._trigger(str(value.get("trigger", ""))),
            "activation": value.get("kind"),
            "rationale": value.get("rationale"),
            "basis": [self._basis_item(item) for item in value.get("basis", [])],
            "command_ids": list(command_ids),
        }
        self._append(space, entry)

    @staticmethod
    def _basis_item(item: JsonObject) -> Entry:
        rendered: Entry = {"kind": item.get("kind"), "ref": item.get("ref")}
        if item.get("note"):
            rendered["note"] = item["note"]
        return rendered

    def _observe_dispatch(self, space: str, key: str, value: JsonObject | None, at: str) -> None:
        if value is None:
            return
        entry: Entry = {
            "at": at,
            "kind": "dispatch",
            "dispatch_id": key.removeprefix(_DISPATCHES),
            "decision_id": value.get("decision_id"),
            "title": value.get("title"),
            "status": value.get("status"),
        }
        if value.get("summary") is not None:
            entry["summary"] = value["summary"]
        if value.get("diagnostics") is not None:
            entry["diagnostics"] = copy.deepcopy(value["diagnostics"])
        self._append(space, entry)

    def _trigger(self, ref: str) -> Entry:
        if ref.startswith("timer:"):
            return {"kind": "timer", "ref": ref}
        if ref.startswith("dispatch:"):
            return {"kind": "dispatch", "ref": ref}
        if ref.startswith("surface:"):
            return {"kind": "surface", "ref": ref}
        if ref in self._outcome_ids:
            return {"kind": "outcome", "ref": ref}
        return {"kind": "event", "ref": ref}

    # ------------------------------------------------------------------ read
    def issued(self, space: str) -> dict[str, int]:
        """How many commands PPMA has issued to each target app in ``space`` (a drain's receipt).

        An app compares its own received count with this: equal means no command is still on
        the wire to it.
        """
        return dict(self._issued.get(space, {}))

    def first(self, space: str) -> int:
        """The oldest cursor still kept in ``space`` (0 if none)."""
        entries = self._entries.get(space)
        return int(entries[0]["cursor"]) if entries else 0

    def snapshot(self, space: str, *, after: int, limit: int) -> tuple[int, list[Entry]]:
        """Return ``(head, page)``: ``space`` entries with ``cursor > after``, at most ``limit``."""
        page = [entry for entry in self._entries.get(space, []) if entry["cursor"] > after][:limit]
        return self._cursors.head(space), copy.deepcopy(page)
