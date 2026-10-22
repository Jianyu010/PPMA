"""#158: replay a complete four-app soak night against a second, isolated SQLite Core.

Reuse the production-path soak driver, including file history import, parallel app events,
streamed commands, stand-in outcomes and the inbox. No live network or engine is available
on replay. Compare causal business records, not diagnostic tap cursors or scheduling order.
"""

import asyncio
import hashlib
import itertools
import json
import re
import socket
import ssl
import sys
import weakref
from collections import Counter
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

import pytest

import ppma.api.imports as imports
import ppma.bootstrap as bootstrap
import ppma.bootstrap.wiring as wiring
import ppma.runtime.observe.liveness as liveness
from ppma.bootstrap import build
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.commander.work import WORK_PREFIX
from ppma.core.facade import SCHEDULING_NOOPS, EpistemicCore
from ppma.core.facade.bursts import Bursts
from ppma.core.records import INBOX_APP
from ppma.core.triggers import EventTrigger, SurfaceChangedTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.replay.cassette import ReplayMiss
from ppma.hyper_agent.ports import AskRequest, ContextBlock, TextShape
from ppma_contracts.standard import COMMAND_OUTCOME
from tests.api import system_helpers as v0
from tests.soak import driver, scenario
from tests.soak.checks import run_checks

AT = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
FAST = {"stall_seconds": 5.0, "phase_timeout": 90.0, "drain_timeout": 30.0}
# Keep barrier failures actionable before the driver cancels its enclosing phase.
BARRIER_TIMEOUT = 30.0


class _FixedDatetime(datetime):
    """Pin only the soak's event times, not asyncio's monotonic timers."""

    @classmethod
    def now(cls, tz: Any = None) -> "_FixedDatetime":
        return cls.fromtimestamp(AT.timestamp(), tz=tz or UTC)


def _ids(start: int = 100) -> Any:
    serial = itertools.count(start)
    return lambda: f"01K{next(serial):023d}"


def _scripted_fake(*, clock: Any) -> FakeAgent:
    """Produce a real command/outcome and dispatch without relying on model text."""
    dispatched = False

    def decide(request: AskRequest) -> dict[str, Any]:
        nonlocal dispatched
        about = v0.external_ids(request)[:1]
        if about and not dispatched:
            dispatched = True
            mission = {
                "goal": "Plan a safe follow-up after the logged activities",
                "context": "Use the imported history and current activity",
                "tools": [],
                "about": about,
                "deadline": None,
            }
            return v0.decide([v0.notify(about, target="diet")], dispatch=mission)
        return v0.SILENT_DECIDE

    report = {
        "outcome": "completed",
        "report": "The follow-up is outlined.",
        "evidence": [],
        "proposed": {"commands": [], "plan": None},
        "report_for_worker": "The follow-up is outlined.",
        "handoff_note": "No outstanding action.",
        "handoff_applied": True,
    }
    return FakeAgent(
        {
            # The imported history seeds the initial opportunity. Concurrent new events must
            # not create competing surface mutations solely because of this fixture script.
            "ingest.extract": v0.extract(),
            "ingest.intake": v0.intake(),
            "command.decide": decide,
            "mission.run": report,
        },
        clock=clock,
    )


def _canon(value: Any) -> Any:
    """Only scheduling provenance differs by contract: engine adapter (#987), surface version.

    A decision's ``surface:<version>`` trigger names *which* surface change ran the folding
    wake. Any change may fold any due record, so which one did follows the lanes' interleaving
    exactly as a scheduling NOOP's text does — and a take's speed, not the night, decides it
    (#1083). The trigger's *kind* still has to agree; only the commit counter is dropped.
    """
    if isinstance(value, dict):
        canon = {key: _canon(item) for key, item in value.items()}
        ref = canon.get("ref")
        if canon.get("kind") == "surface" and isinstance(ref, str):
            canon["ref"] = re.sub(r"^surface:\d+$", "surface", ref)
        return canon
    if isinstance(value, list):
        return [_canon(item) for item in value]
    if isinstance(value, str):
        # Normalize only a complete adapter provenance token, never business prose.
        text = re.sub(r"^(?:record|replay):(?=[A-Za-z0-9_-]+$)", "cassette:", value)
        return re.sub(r"^surface:\d+$", "surface", text)
    return value


def _burst_names(
    rows: list[dict[str, Any]], states: dict[str, Any] | None = None
) -> dict[str, str]:
    """Name a burst by the events it took in, not by the ULID slot it took.

    A burst's own work record is not in the ledger: the decisions it took in name it in
    ``basis``, one per event, and the text they were stamped with names it too. Which slot a
    burst draws from follows the lanes' interleaving exactly as a scheduling NOOP's slot does
    (#1083), but the events a burst took in are the night's, so they name it here.

    The ``decisions/`` state is read as well as the ledger: a decision committed after the
    tap's snapshot keeps its burst ref there, and a burst the snapshot missed would otherwise
    keep the lane-chosen ULID the ledger pairing exists to rename.
    """
    members: dict[str, set[str]] = {}

    def take(burst: Any, event: Any) -> None:
        assert isinstance(burst, str), "burst basis without a ref"
        assert isinstance(event, str), "burst-folded decision without an event trigger"
        members.setdefault(burst, set()).add(event)

    for row in rows:
        trigger = row.get("trigger")
        if row.get("kind") != "decision" or not isinstance(trigger, dict):
            continue
        if trigger.get("kind") != "event" or not isinstance(trigger.get("ref"), str):
            continue
        for ref in row.get("basis") or ():
            if isinstance(ref, dict) and ref.get("kind") == "burst":
                take(ref.get("ref"), trigger["ref"])
    for value in (states or {}).values():
        if not isinstance(value, dict):
            continue
        event = value.get("trigger")
        # A state record's trigger is the bare ref the tap classifies: everything without a
        # known prefix reads as an event there, which is exactly the membership test here.
        if not isinstance(event, str) or event.startswith(("timer:", "dispatch:", "surface:")):
            continue
        for ref in value.get("basis") or ():
            if isinstance(ref, dict) and ref.get("kind") == "burst":
                take(ref.get("ref"), event)
    return {burst: "+".join(sorted(events)) for burst, events in members.items()}


def _name_bursts(value: Any, names: dict[str, str]) -> Any:
    """Replace a burst's ULID with its name, in ``basis`` refs and in stamped text alike.

    Only the engine's own stamped text names a burst, so the substitution stays inside the
    one field where a bare ID is a reference.
    """
    if isinstance(value, dict):
        named = {key: _name_bursts(item, names) for key, item in value.items()}
        ref = named.get("ref")
        if named.get("kind") == "burst" and isinstance(ref, str) and ref in names:
            named["ref"] = names[ref]
        return named
    if isinstance(value, list):
        return [_name_bursts(item, names) for item in value]
    if isinstance(value, str):
        for burst, name in names.items():
            value = value.replace(burst, name)
        return value
    return value


def _bag(rows: list[dict[str, Any]], *, tap: bool = False) -> Counter[str]:
    """Concurrent siblings may reorder; preserve their IDs and all causal references."""
    return Counter(
        json.dumps(
            _canon(
                {key: value for key, value in row.items() if not tap or key not in {"cursor", "at"}}
            ),
            sort_keys=True,
            ensure_ascii=False,
        )
        for row in rows
    )


def _bag_difference(
    recorded: list[dict[str, Any]],
    replayed: list[dict[str, Any]],
    *,
    tap: bool = False,
    limit: int = 20,
) -> str:
    """The entries that differ, whole, so a failure names its field instead of "one entry".

    Both sides are multisets: concurrent rows may reorder but every field of every row is
    compared. Only the first ``limit`` rows of each side are printed; the counts say whether
    more remain.
    """
    before, after = _bag(recorded, tap=tap), _bag(replayed, tap=tap)
    missing, extra = before - after, after - before
    shown = "\n".join(f"  {row}" for row in list(missing.elements())[:limit])
    added = "\n".join(f"  {row}" for row in list(extra.elements())[:limit])
    return (
        f"ledger bags differ ({sum(before.values())} recorded, {sum(after.values())} replayed):\n"
        f"recorded only ({sum(missing.values())}):\n{shown}\n"
        f"replayed only ({sum(extra.values())}):\n{added}"
    )


def _decision_rows(rows: list[dict[str, Any]], decision_ids: set[str]) -> list[dict[str, Any]]:
    """The ledger's decision rows for ``decision_ids``, with the fields that identify a wake."""
    return [
        {
            key: row.get(key)
            for key in ("kind", "decision_id", "trigger", "activation", "rationale", "basis")
        }
        for row in rows
        if row.get("kind") == "decision" and row.get("decision_id") in decision_ids
    ]


def _scheduling(row: Any) -> bool:
    """True for a decision that records *how* a change was scheduled, not one about it.

    A surface change that arrived while a wake held the command lock, a change with no wake
    left due, an import open its finish already did: these NOOPs say when work was coalesced
    into a wake (``SCHEDULING_NOOPS``). Both takes of the night record the same text, but
    whether one is recorded at all, and which ID it takes, follows the lanes' interleaving —
    so it is not an identity two isolated cores must agree on (#1083).

    The NOOP kind is required as well as the text: the ledger row carries it as
    ``activation``, a ``decisions/`` record as ``kind``, and a genuine decision that happens
    to share one of these sentences must stay in the comparison.
    """
    if not isinstance(row, dict) or row.get("rationale") not in SCHEDULING_NOOPS:
        return False
    return row.get("activation", row.get("kind")) == "noop"


def _without_scheduling(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ledger's rows without the NOOP decisions that only record scheduling (#1083)."""
    return [row for row in rows if row.get("kind") != "decision" or not _scheduling(row)]


def _without_scheduling_records(records: dict[str, Any]) -> dict[str, Any]:
    """``decisions/`` state without the records that hold only a scheduling NOOP (#1083)."""
    return {key: value for key, value in records.items() if not _scheduling(value)}


def _outcome_id_mapping(
    recorded: list[dict[str, Any]], replayed: list[dict[str, Any]]
) -> dict[str, str]:
    """Map the decision IDs the lane interleaving may have moved, and nothing else.

    ULID serial allocation is sensitive to concurrent, otherwise independent lane
    tasks, and every decision draws from the same pinned sequence — including the
    scheduling NOOPs that are dropped from the comparison. An outcome decision is
    anchored by the *same* incoming outcome event; every other decision is paired by
    its full content, surface version aside. Never discard an identifier: rename its
    references consistently, after proving the decisions have identical other fields.
    """

    def outcomes(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            trigger = row.get("trigger")
            if row.get("kind") != "decision" or not isinstance(trigger, dict):
                continue
            if trigger.get("kind") != "outcome":
                continue
            ref = trigger.get("ref")
            assert isinstance(ref, str), "outcome trigger must be a string"
            assert ref, "missing outcome trigger"
            assert ref not in found, "duplicate outcome trigger"
            assert isinstance(row.get("decision_id"), str), "missing outcome decision ID"
            found[ref] = row
        return found

    rec, rep = outcomes(recorded), outcomes(replayed)
    assert rec.keys() == rep.keys(), "record/replay outcomes have different causes"
    mapping: dict[str, str] = {}
    for ref, before in rec.items():
        after = rep[ref]

        def without_id(row: dict[str, Any]) -> dict[str, Any]:
            # Same diagnostic-only exclusion as _bag(..., tap=True).
            return {
                key: value
                for key, value in row.items()
                if key not in {"decision_id", "cursor", "at"}
            }

        assert _canon(without_id(before)) == _canon(without_id(after)), (
            f"outcome decision changed semantically: {ref}"
        )
        source, target = after["decision_id"], before["decision_id"]
        if source != target:
            assert source not in mapping, "duplicate replay outcome ID"
            assert target not in mapping.values(), "duplicate recorded outcome ID"
            mapping[source] = target

    def decision_ids(rows: list[dict[str, Any]]) -> list[str]:
        return [
            row["decision_id"]
            for row in _without_scheduling(rows)
            if row.get("kind") == "decision" and isinstance(row.get("decision_id"), str)
        ]

    def semantic(row: dict[str, Any]) -> str:
        """A decision's content: everything but the ID and the surface change that ran it."""
        return json.dumps(
            _canon(
                {
                    key: value
                    for key, value in row.items()
                    if key not in {"decision_id", "cursor", "at"}
                }
            ),
            sort_keys=True,
            ensure_ascii=False,
        )

    def unpaired(rows: list[dict[str, Any]], taken: set[str]) -> dict[str, list[str]]:
        """The remaining decisions' contents, each with the IDs that hold it."""
        grouped: dict[str, list[str]] = {}
        for row in rows:
            identifier = row.get("decision_id")
            if row.get("kind") != "decision" or not isinstance(identifier, str):
                continue
            if _scheduling(row) or identifier in taken:
                continue
            grouped.setdefault(semantic(row), []).append(identifier)
        return grouped

    # An ID can also move because a scheduling NOOP took the ULID slot just before a real
    # decision: the NOOP itself is dropped, but its slot is not. Which slot it took follows
    # the lanes' interleaving (#1083), so pair the remaining decisions by content — an ID may
    # only move to a decision identical in every other field — and rename consistently.
    recorded_taken = {row["decision_id"] for row in rec.values()}
    replayed_taken = {row["decision_id"] for row in rep.values()}
    recorded_groups = unpaired(recorded, recorded_taken)
    replayed_groups = unpaired(replayed, replayed_taken)
    rec_only = recorded_groups.keys() - replayed_groups.keys()
    rep_only = replayed_groups.keys() - recorded_groups.keys()
    only_recorded = {i for content in rec_only for i in recorded_groups[content]}
    only_replayed = {i for content in rep_only for i in replayed_groups[content]}
    assert not (rec_only | rep_only), (
        "non-outcome decisions changed semantically: "
        f"record_only={_decision_rows(recorded, only_recorded)} "
        f"replay_only={_decision_rows(replayed, only_replayed)}"
    )
    for content, targets in recorded_groups.items():
        sources = replayed_groups[content]
        assert len(targets) == len(sources), "non-outcome decision multiplicity changed"
        for target, source in zip(sorted(targets), sorted(sources), strict=True):
            if source == target:
                continue
            assert source not in mapping, f"duplicate replay decision ID: {source}"
            assert target not in mapping.values(), f"duplicate recorded decision ID: {target}"
            mapping[source] = target

    # A rename cannot capture another decision, or hide duplicated IDs. The scheduling NOOPs
    # are left out: their ID belongs to the lane interleaving, not to a decision (#1083).
    recorded_ids, replayed_ids = decision_ids(recorded), decision_ids(replayed)
    assert len(recorded_ids) == len(set(recorded_ids)), "duplicate record decision ID"
    assert len(replayed_ids) == len(set(replayed_ids)), "duplicate replay decision ID"
    # This fixture pins the ingress/surface/dispatch IDs. Any drift beyond the
    # independently scheduled decisions above is unexpected and remains a failure.
    rec_set = set(recorded_ids)
    rep_set = {mapping.get(value, value) for value in replayed_ids}
    only_recorded, only_replayed = rec_set - rep_set, rep_set - rec_set
    assert rec_set == rep_set, (
        f"non-outcome decision IDs diverged: record_only={sorted(only_recorded)} "
        f"replay_only={sorted(only_replayed)}; "
        f"held by recorded={_decision_rows(recorded, only_recorded)} "
        f"held by replayed={_decision_rows(replayed, only_replayed)}"
    )
    return mapping


def _state_id_mapping(
    recorded: dict[str, Any], replayed: dict[str, Any], mapping: dict[str, str]
) -> dict[str, str]:
    """Pair `decisions/` records the ledger could not, by the same content rule.

    The ledger is a tap's snapshot of commits as they landed; ``decisions/`` is the commit
    itself. A decision can therefore reach the state dump without a row the ledger comparison
    saw, and its ULID slot follows the lanes like every other decision's (#1083). Only records
    the ledger pairing did not already name are paired here, by content.
    """

    def groups(records: dict[str, Any], taken: set[str]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for key, value in records.items():
            prefix, _, identifier = key.rpartition("/")
            if prefix != "decisions" or identifier in taken or _scheduling(value):
                continue
            content = json.dumps(_canon(value), sort_keys=True, ensure_ascii=False)
            found.setdefault(content, []).append(identifier)
        return found

    recorded_groups = groups(recorded, set(mapping.values()))
    replayed_groups = groups(replayed, set(mapping))
    rec_only = recorded_groups.keys() - replayed_groups.keys()
    rep_only = replayed_groups.keys() - recorded_groups.keys()
    assert not (rec_only | rep_only), (
        "decisions state changed semantically: "
        f"record_only={sorted(i for k in rec_only for i in recorded_groups[k])} "
        f"replay_only={sorted(i for k in rep_only for i in replayed_groups[k])}"
    )
    for content, targets in recorded_groups.items():
        sources = replayed_groups[content]
        assert len(targets) == len(sources), "decision state multiplicity changed: " + content
        for target, source in zip(sorted(targets), sorted(sources), strict=True):
            if source == target:
                continue
            assert source not in mapping, f"duplicate replay decision ID: {source}"
            assert target not in mapping.values(), f"duplicate recorded decision ID: {target}"
            mapping[source] = target
    return mapping


def _rekey_outcomes(value: Any, mapping: dict[str, str], *, field: str = "") -> Any:
    """Rename only typed decision-id fields and exact `decisions/<id>` state keys.

    Business prose containing a bare ID is not necessarily an identifier reference.
    """
    if isinstance(value, dict):

        def state_key(key: str) -> str:
            prefix, sep, identifier = key.rpartition("/")
            if sep and prefix == "decisions" and identifier in mapping:
                return f"decisions/{mapping[identifier]}"
            return key

        aligned: dict[str, Any] = {}
        sources: dict[str, str] = {}
        for key, item in value.items():
            mapped_key = state_key(key)
            assert mapped_key not in aligned, (
                f"decision state key collision: {key} and {sources.get(mapped_key)} "
                f"both become {mapped_key}"
            )
            sources[mapped_key] = key
            aligned[mapped_key] = _rekey_outcomes(item, mapping, field=key)
        return aligned
    if isinstance(value, list):
        return [_rekey_outcomes(item, mapping, field=field) for item in value]
    if isinstance(value, str) and field == "decision_id":
        return mapping.get(value, value)
    return value


def _outcome_example(decision_id: str, ref: str = "outcome-1") -> dict[str, Any]:
    return {
        "kind": "decision",
        "decision_id": decision_id,
        "trigger": {"kind": "outcome", "ref": ref},
        "activation": "update_state",
        "rationale": "outcome: no records beyond the command having run",
        "basis": [{"kind": "event", "ref": ref}],
        "command_ids": [],
    }


def test_outcome_id_mapping_preserves_timer_causality() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    timer = {
        "kind": "timer",
        "timer_id": "expiry:command-1",
        "name": "command_expiry",
        "status": "discarded",
        "decision_id": "decision-a",
    }
    remapped_timer = {**timer, "decision_id": "decision-b"}
    old, new = [before, timer], [after, remapped_timer]
    assert _bag(old) != _bag(new)
    mapping = _outcome_id_mapping(old, new)
    assert mapping == {"decision-b": "decision-a"}
    assert _bag(old) == _bag(_rekey_outcomes(new, mapping))
    assert _rekey_outcomes({"decisions/decision-b": after}, mapping) == {
        "decisions/decision-a": before
    }


def test_outcome_id_mapping_rejects_semantic_change() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    after["rationale"] = "a different decision"
    with pytest.raises(AssertionError, match="changed semantically"):
        _outcome_id_mapping([before], [after])


def test_outcome_id_mapping_ignores_only_tap_diagnostics() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    before.update({"cursor": 12, "at": "2026-10-21T12:00:00Z"})
    after.update({"cursor": 18, "at": "2026-10-21T12:00:01Z"})
    assert _outcome_id_mapping([before], [after]) == {"decision-b": "decision-a"}
    after["basis"] = [{"kind": "event", "ref": "unrelated"}]
    with pytest.raises(AssertionError, match="changed semantically"):
        _outcome_id_mapping([before], [after])


def test_outcome_id_mapping_rejects_missing_or_duplicate_causes() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    with pytest.raises(AssertionError, match="different causes"):
        _outcome_id_mapping([before], [_outcome_example("decision-b", "other-outcome")])
    with pytest.raises(AssertionError, match="duplicate outcome trigger"):
        _outcome_id_mapping([before], [after, _outcome_example("decision-c")])


def test_outcome_id_mapping_does_not_hide_broken_timer_reference() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    old = [before, {"kind": "timer", "decision_id": "decision-a", "status": "discarded"}]
    broken = [after, {"kind": "timer", "decision_id": "unrelated", "status": "discarded"}]
    mapping = _outcome_id_mapping(old, broken)
    assert _bag(old) != _bag(_rekey_outcomes(broken, mapping))


def test_outcome_id_mapping_pairs_other_decisions_by_content() -> None:
    """A surface decision's ID may move with its scheduling slot, never with its content.

    A scheduling NOOP takes an ID from the same pinned sequence, and whether it came just
    before a wake's decision follows the lanes' interleaving (#1083). The trigger's surface
    version is that same provenance. Everything else has to be identical to move an ID.
    """
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    ordinary = {
        "kind": "decision",
        "decision_id": "ordinary-a",
        "trigger": {"kind": "surface", "ref": "surface:3"},
        "rationale": "silence: nothing worth doing",
    }
    shifted = {
        **ordinary,
        "decision_id": "ordinary-b",
        "trigger": {"kind": "surface", "ref": "surface:4"},
    }
    mapping = _outcome_id_mapping([before, ordinary], [after, shifted])
    assert mapping == {"decision-b": "decision-a", "ordinary-b": "ordinary-a"}
    assert _bag([before, ordinary]) == _bag(_rekey_outcomes([after, shifted], mapping))


def test_outcome_id_mapping_rejects_other_decision_content_drift() -> None:
    before, after = _outcome_example("decision-a"), _outcome_example("decision-b")
    ordinary = {
        "kind": "decision",
        "decision_id": "ordinary-a",
        "trigger": {"kind": "surface", "ref": "surface:3"},
        "rationale": "silence: nothing worth doing",
    }
    changed = {
        **ordinary,
        "decision_id": "ordinary-b",
        "rationale": "a different decision",
    }
    with pytest.raises(AssertionError, match="changed semantically"):
        _outcome_id_mapping([before, ordinary], [after, changed])


def test_outcome_id_mapping_does_not_rewrite_business_prose() -> None:
    original = {
        "decision_id": "decision-b",
        "rationale": "decision-b",
        "text": "decision-b",
        "other_id": "decision-b",
    }
    assert _rekey_outcomes(original, {"decision-b": "decision-a"}) == {
        **original,
        "decision_id": "decision-a",
    }


def _taken_in(event: str, burst: str, decision: str) -> dict[str, Any]:
    """One decision a burst committed: an event it took in, named by the burst's ULID."""
    return {
        "kind": "decision",
        "decision_id": decision,
        "trigger": {"kind": "event", "ref": event},
        "activation": "update_state",
        "rationale": f"taken in with burst {burst}",
        "basis": [{"kind": "burst", "ref": burst}],
        "command_ids": [],
    }


def test_burst_names_identify_a_burst_by_the_events_it_took_in() -> None:
    """Which ULID slot a burst takes follows the lanes; the events it took in do not (#1083)."""
    recorded = [_taken_in("event-a", "burst-1", "d1"), _taken_in("event-b", "burst-1", "d2")]
    replayed = [_taken_in("event-a", "burst-2", "d1"), _taken_in("event-b", "burst-2", "d2")]
    assert _burst_names(recorded) == {"burst-1": "event-a+event-b"}
    assert _burst_names(replayed) == {"burst-2": "event-a+event-b"}
    assert _name_bursts(recorded, _burst_names(recorded)) == _name_bursts(
        replayed, _burst_names(replayed)
    )


def _state_decision(
    identifier: str, rationale: str = "silence: nothing worth doing", kind: str = "update_state"
) -> Any:
    """One ``decisions/`` record, as the state dump holds it."""
    return {
        f"decisions/{identifier}": {
            "kind": kind,
            "rationale": rationale,
            "trigger": "surface:3",
            "basis": [],
        }
    }


def test_state_id_mapping_pairs_a_decision_the_ledger_missed() -> None:
    """A state record without a ledger row still moves with its slot (#1083)."""
    recorded = {**_state_decision("d-1"), **_state_decision("d-3", "taken in")}
    replayed = {**_state_decision("d-1"), **_state_decision("d-2", "taken in")}
    mapping = _state_id_mapping(recorded, replayed, {})
    assert mapping == {"d-2": "d-3"}
    assert _rekey_outcomes(replayed, mapping) == recorded


def test_state_id_mapping_leaves_paired_decisions_alone() -> None:
    """An ID the ledger already renamed is not paired again."""
    recorded = {**_state_decision("d-1"), **_state_decision("d-3")}
    replayed = {**_state_decision("d-1"), **_state_decision("d-2")}
    assert _state_id_mapping(recorded, replayed, {"d-2": "d-3"}) == {"d-2": "d-3"}


def test_state_id_mapping_ignores_a_scheduling_noop_slot() -> None:
    """How a change was scheduled is not a decision the two takes must agree on (#1083)."""
    recorded = _state_decision("d-1")
    replayed = {
        **_state_decision("d-1"),
        **_state_decision("d-2", min(SCHEDULING_NOOPS), kind="noop"),
    }
    assert _state_id_mapping(recorded, replayed, {}) == {}


def test_state_id_mapping_rejects_content_drift() -> None:
    """A state decision may move slots, never change what it decided."""
    recorded = {**_state_decision("d-1"), **_state_decision("d-3", "one thing")}
    replayed = {**_state_decision("d-1"), **_state_decision("d-2", "another thing")}
    with pytest.raises(AssertionError, match="decisions state changed semantically"):
        _state_id_mapping(recorded, replayed, {})


def test_burst_names_keep_membership_drift_visible() -> None:
    """A burst that took in different events is a different night, not a moved slot."""
    recorded = [_taken_in("event-a", "burst-1", "d1"), _taken_in("event-b", "burst-1", "d2")]
    replayed = [_taken_in("event-a", "burst-2", "d1")]
    assert sorted(_burst_names(recorded).values()) != sorted(_burst_names(replayed).values())


def test_burst_names_read_a_burst_the_tap_snapshot_missed() -> None:
    """A decision only the state dump kept still names the burst it took in (#1083)."""
    taken_in = {
        "kind": "update_state",
        "rationale": "taken in with burst burst-1",
        "trigger": "event-a",
        "basis": [{"kind": "burst", "ref": "burst-1"}],
    }
    states = {"decisions/d-1": taken_in}
    assert _burst_names([], states) == {"burst-1": "event-a"}
    states["decisions/d-2"] = {
        **taken_in,
        "trigger": "surface:3",
        "basis": [{"kind": "burst", "ref": "burst-9"}],
    }
    # A surface change is not an event the burst took in: it names no membership.
    assert _burst_names([], states) == {"burst-1": "event-a"}


def test_a_decision_that_only_shares_the_scheduling_text_is_kept() -> None:
    """The NOOP kind is what makes a decision scheduling, never the sentence alone (#1083)."""
    text = min(SCHEDULING_NOOPS)
    noop_row = {"kind": "decision", "activation": "noop", "rationale": text}
    noop_state = {"kind": "noop", "rationale": text}
    genuine_row = {"kind": "decision", "activation": "update_state", "rationale": text}
    genuine_state = {"kind": "update_state", "rationale": text}
    assert _scheduling(noop_row)
    assert _scheduling(noop_state)
    assert not _scheduling(genuine_row)
    assert not _scheduling(genuine_state)


@pytest.mark.parametrize(
    "broken",
    [
        "wrong_valid_timer_link",
        "changed_timer_deadline",
        "changed_timer_status",
        "missing_timer",
        "unrelated_event_id",
        "wrong_valid_dispatch_link",
    ],
)
def test_outcome_mapping_rejects_crosslinks_and_drift(broken: str) -> None:
    """Even valid alternative decision IDs must not be substituted for a causal parent."""
    record = [
        _outcome_example("d1", "e1"),
        _outcome_example("d2", "e2"),
        {
            "kind": "timer",
            "timer_id": "expiry:c1",
            "name": "command_expiry",
            "status": "discarded",
            "due_at": "2026-10-21T13:01:00+00:00",
            "decision_id": "d1",
        },
        {"kind": "outcome", "command_id": "c1", "message_id": "m1"},
    ]
    replay: list[dict[str, Any]] = json.loads(json.dumps(record))
    replay[0]["decision_id"] = "r1"
    replay[1]["decision_id"] = "r2"
    replay[2]["decision_id"] = "r1"
    if broken == "wrong_valid_timer_link":
        replay[2]["decision_id"] = "r2"
    elif broken == "changed_timer_deadline":
        replay[2]["due_at"] = "2026-10-21T13:02:00+00:00"
    elif broken == "changed_timer_status":
        replay[2]["status"] = "pending"
    elif broken == "missing_timer":
        replay.pop(2)
    elif broken == "unrelated_event_id":
        replay[-1]["message_id"] = "m2"
    elif broken == "wrong_valid_dispatch_link":
        record.append({"kind": "dispatch", "dispatch_id": "x1", "decision_id": "d1"})
        replay.append({"kind": "dispatch", "dispatch_id": "x1", "decision_id": "r2"})
    mapping = _outcome_id_mapping(record, replay)
    assert _bag(record) != _bag(_rekey_outcomes(replay, mapping))


def test_outcome_mapping_rejects_decision_state_key_collision() -> None:
    """A replay rename must not silently overwrite another persisted decision."""
    with pytest.raises(AssertionError, match="decision state key collision"):
        _rekey_outcomes(
            {"decisions/d1": {}, "decisions/r1": {}},
            {"r1": "d1"},
        )


def _dispatch_status_id_mapping(
    recorded: list[dict[str, Any]], replayed: list[dict[str, Any]]
) -> dict[str, str]:
    """Map only identical, uniquely identified dispatch status message causes.

    Status events have transport-generated message IDs, not outcome decision IDs.
    Compare complete payloads and metadata before mapping those IDs alone.
    """

    def statuses(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        found: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row.get("type") != "ppma.dispatch_updated":
                continue
            payload = row.get("payload")
            assert isinstance(payload, dict), "malformed dispatch status payload"
            dispatch_id = payload.get("dispatch_id")
            status = payload.get("status")
            assert isinstance(dispatch_id, str), "missing dispatch status parent"
            assert isinstance(status, str), "missing dispatch status kind"
            key = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            assert key not in found, "ambiguous duplicate dispatch status"
            assert isinstance(row.get("id"), str), "missing dispatch status message ID"
            found[key] = row
        return found

    before, after = statuses(recorded), statuses(replayed)
    assert before.keys() == after.keys(), "dispatch statuses or parents diverged"
    mapping: dict[str, str] = {}
    for key, rec in before.items():
        rep = after[key]
        record_fields = {name: value for name, value in rec.items() if name != "id"}
        replay_fields = {name: value for name, value in rep.items() if name != "id"}
        assert _canon(record_fields) == _canon(replay_fields), (
            "dispatch status message content diverged"
        )
        source, target = rep["id"], rec["id"]
        if source != target:
            assert source not in mapping, "duplicate replay status message ID"
            assert target not in mapping.values(), "duplicate recorded status message ID"
            mapping[source] = target

    def all_ids(rows: list[dict[str, Any]]) -> list[str]:
        return [row["id"] for row in rows if isinstance(row.get("id"), str)]

    a, b = all_ids(recorded), all_ids(replayed)
    assert len(a) == len(set(a)), "duplicate recorded message ID"
    assert len(b) == len(set(b)), "duplicate replay message ID"
    aligned = [
        mapping.get(row["id"], row["id"])
        if row.get("type") == "ppma.dispatch_updated"
        else row["id"]
        for row in replayed
    ]
    assert set(a) == set(aligned), "unrelated message IDs differ, or status IDs collide"
    return mapping


def _rekey_dispatch_status_messages(
    rows: list[dict[str, Any]], mapping: dict[str, str]
) -> list[dict[str, Any]]:
    """Change only the message ID of an already proven dispatch status pair."""
    updated: list[dict[str, Any]] = []
    for row in rows:
        if row.get("type") == "ppma.dispatch_updated":
            updated.append({**row, "id": mapping.get(row["id"], row["id"])})
        else:
            updated.append(row)
    return updated


def _dispatch_message(
    message_id: str, *, dispatch_id: str = "dispatch-1", status: str = "reviewing"
) -> dict[str, Any]:
    return {
        "id": message_id,
        "type": "ppma.dispatch_updated",
        "payload": {"dispatch_id": dispatch_id, "status": status, "progress": None},
        "occurred_at": "2026-10-21T12:00:00Z",
        "source": {"app": "ppma"},
    }


def test_dispatch_status_message_id_causal_mapping() -> None:
    recorded = [_dispatch_message("status-167")]
    replayed = [_dispatch_message("status-166")]
    mapping = _dispatch_status_id_mapping(recorded, replayed)
    assert mapping == {"status-166": "status-167"}
    assert _rekey_dispatch_status_messages(replayed, mapping) == recorded


@pytest.mark.parametrize(
    "changed",
    [
        "wrong_parent",
        "wrong_status",
        "wrong_progress",
        "wrong_timestamp",
        "missing_status",
        "duplicate_status",
        "unrelated_id",
        "id_collision",
    ],
)
def test_dispatch_status_message_id_mapping_rejects_drift(changed: str) -> None:
    recorded = [
        _dispatch_message("status-167"),
        {"id": "external-id", "type": "diet.meal_logged", "payload": {"meal": "lunch"}},
    ]
    replayed = json.loads(json.dumps(recorded))
    replayed[0]["id"] = "status-166"
    if changed == "wrong_parent":
        replayed[0]["payload"]["dispatch_id"] = "other-dispatch"
    elif changed == "wrong_status":
        replayed[0]["payload"]["status"] = "completed"
    elif changed == "wrong_progress":
        replayed[0]["payload"]["progress"] = 0.5
    elif changed == "wrong_timestamp":
        replayed[0]["occurred_at"] = "2026-10-21T12:01:00Z"
    elif changed == "missing_status":
        replayed.pop(0)
    elif changed == "duplicate_status":
        replayed.append(_dispatch_message("other-status"))
    elif changed == "unrelated_id":
        replayed[-1]["id"] = "different-event"
    elif changed == "id_collision":
        replayed[-1]["id"] = "status-167"
    with pytest.raises(AssertionError):
        _dispatch_status_id_mapping(recorded, replayed)


def test_scheduling_noops_hold_no_decision_identity() -> None:
    """How wakes were coalesced is scheduling: its ID and count follow the lanes (#1083)."""
    scheduling = [
        {"kind": "decision", "decision_id": f"noop-{index}", "activation": "noop", "rationale": why}
        for index, why in enumerate(sorted(SCHEDULING_NOOPS))
    ]
    real = {"kind": "decision", "decision_id": "real", "activation": "noop", "rationale": "x"}
    kept = {"kind": "decision", "decision_id": "kept", "activation": "command", "rationale": "why"}
    rows: list[dict[str, Any]] = [
        *scheduling,
        real,
        kept,
        {"kind": "event", "event_id": "evt"},
    ]
    assert [row.get("decision_id") for row in _without_scheduling(rows)] == ["real", "kept", None]
    records = {"decisions/noop-0": scheduling[0], "decisions/real": real, "surface/entries/a": 1}
    assert _without_scheduling_records(records) == {
        "decisions/real": real,
        "surface/entries/a": 1,
    }


async def _wait_for_settled_work(app: Any) -> None:
    """Wait until no command or dispatch is still owed a closing decision.

    The commander wakes and closes finished work on the lane that answered it; a gate ask
    composed while one of those wakes is still due renders a different ``open_work`` slice,
    so the record and replay takes would ask different questions. Bounded, so a wake that
    never closes its work names itself instead of hanging the night.
    """
    state = app.state.runtime._state
    assert state is not None, "the soak app must keep state"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BARRIER_TIMEOUT
    while True:
        records = await state.list(scenario.SPACE, prefix=WORK_PREFIX)
        pending = sorted(r.key for r in records if r.value.get("status") != "settled")
        if not pending:
            return
        if loop.time() >= deadline:
            raise AssertionError(f"work did not settle before the operations: {pending}")
        await asyncio.sleep(0.01)


def _pin_operation_ingress(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept concurrently scheduled app posts in the same event order on both takes.

    The soak driver still creates all operation tasks in parallel; only their
    short HTTP acceptance is sequenced. Background gate/extract continue in
    parallel, and the burst barrier below synchronizes their completion.
    An ordered EVENTS block is part of the strict cassette request identity.
    """
    order = {message.id: i for i, message in enumerate(scenario.operations(AT))}
    accepted: dict[driver.Night, list[asyncio.Event]] = {}
    original_post = driver.Night._post

    async def ordered_post(self: driver.Night, phase: str, *messages: Any) -> None:
        if phase != "operations" or len(messages) != 1 or messages[0].id not in order:
            await original_post(self, phase, *messages)
            return
        index = order[messages[0].id]
        stages = accepted.setdefault(self, [asyncio.Event() for _ in order])
        if not index:
            await _wait_for_settled_work(self._app)
        if index:
            try:
                await asyncio.wait_for(stages[index - 1].wait(), timeout=BARRIER_TIMEOUT)
            except TimeoutError as exc:
                raise AssertionError(
                    f"operation {messages[0].id} was not preceded by accepted "
                    f"operation {scenario.operations(AT)[index - 1].id}"
                ) from exc
        try:
            await original_post(self, phase, *messages)
        finally:
            stages[index].set()

    monkeypatch.setattr(driver.Night, "_post", ordered_post)


def _pin_transport_observation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Observe the connected streams once, before any history event, in a fixed order.

    The liveness observer is the last event producer outside the test's barriers: its
    background loop polls once a second, so the ``ppma.app_stream_status`` event of a
    stream can land at any point of the history or operations phase. Every such event
    commits an entry, which changes the next gate's surface slice and TOOLS' ``connected``
    flags, so the record and the replay would ask different questions (and the replayed
    ledger would carry the entry at a different position). Poll explicitly after the
    driver connected every stand-in, settle those events, then import the history.
    """
    original_import_history = driver.Night._import_history

    async def pinned_start(self: liveness.Liveness, spaces: list[str]) -> None:
        async with self._lock:
            for space in spaces:
                await self._read(space)
        # No background loop: pinned_import_history observes the streams exactly once,
        # after the driver has opened every stand-in's stream.

    async def pinned_import_history(self: driver.Night, phase: str) -> None:
        observer = self._app.state.runtime.liveness
        expected = {(scenario.SPACE, app) for app in (*scenario.APPS, INBOX_APP)}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + BARRIER_TIMEOUT
        while not expected <= set(observer.delivery.listening):
            if loop.time() >= deadline:
                missing = sorted(expected - set(observer.delivery.listening))
                raise AssertionError(f"streams were not connected before history: {missing}")
            await asyncio.sleep(0.01)
        await observer.poll()
        settled = await self._bounded(
            "transport",
            f"/_local/settle?space={scenario.SPACE}",
            {"timeout": self._drain_timeout},
            self._drain_timeout + driver.CLIENT_MARGIN_S,
        )
        assert settled is not None, "the transport observation did not settle"
        assert settled.status == 200, f"the transport observation did not settle: {settled!r}"
        await original_import_history(self, phase)

    monkeypatch.setattr(liveness.Liveness, "start", pinned_start)
    monkeypatch.setattr(driver.Night, "_import_history", pinned_import_history)


def _pin_parallel_burst(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """Let all three parallel operations finish preparing before one jurisdiction burst.

    Preparing happens outside the ingest lock (#859). Without this test-only barrier,
    record's cassette writes and replay's faster hits can partition the same three
    events into different jurisdiction asks, which must (correctly) have different keys.
    The real scheduler and the cassette's strict matching are left unchanged.
    """
    expected = {message.id for message in scenario.operations(AT)}
    ready: dict[Bursts, set[str]] = {}
    barriers: dict[Bursts, asyncio.Event] = {}
    groups: list[tuple[str, ...]] = []
    original_ready, original_take = Bursts.ready, Bursts.take

    async def pinned_ready(self: Bursts, space: str, event_id: str, prepared: Any) -> None:
        await original_ready(self, space, event_id, prepared)
        if event_id in expected:
            seen = ready.setdefault(self, set())
            seen.add(event_id)
            if seen == expected:
                barriers.setdefault(self, asyncio.Event()).set()

    async def pinned_take(self: Bursts, space: str, own_event_id: str) -> Any:
        if own_event_id in expected:
            try:
                await asyncio.wait_for(
                    barriers.setdefault(self, asyncio.Event()).wait(), timeout=BARRIER_TIMEOUT
                )
            except TimeoutError as exc:
                missing = sorted(expected - ready.get(self, set()))
                raise AssertionError(
                    f"parallel operations did not become ready: {missing}"
                ) from exc
        result = await original_take(self, space, own_event_id)
        if own_event_id in expected and result[0]:
            groups.append(tuple(member.event_id for member in result[0]))
        return result

    monkeypatch.setattr(Bursts, "ready", pinned_ready)
    monkeypatch.setattr(Bursts, "take", pinned_take)
    return groups


class _WakeGate(Protocol):
    """What the pins read of the facade: its commit, its wake loop, and its command lock."""

    _commit: Any
    _wake: Any

    def _command_lock(self, space: str) -> Any: ...


async def _open_work(core: _WakeGate, space: str) -> list[str]:
    """Dispatches a wake would still fold as open work (``relied_on``)."""
    work = await core._commit.work(space)
    return sorted(
        f"dispatch {record.id}"
        for record in work.values()
        if record.kind == "dispatch" and not record.finished
    )


async def _due_wakes(core: _WakeGate, space: str) -> list[str]:
    """Wake records a wake reading the space right now would fold."""
    return sorted(
        f"wake {record.key} {sorted(record.value.get('kinds') or ())}"
        for record in await core._commit.state.list(space, prefix=WAKE_PREFIX)
    )


async def _between_wakes(core: _WakeGate, space: str, run: Any, *, surface: str) -> Any:
    """``run()`` under the command lock once no wake would read the space half-way.

    A mission report closes the dispatch's work record, which every wake folds as open work
    (``relied_on``), and writes a wake record of its own that a wake then folds. A wake that
    reads either one before its commit sees the record as open; when the commit lands the
    facade reruns the ask with it folded in (``ReliedOnChanged``). Whether that rerun happens,
    and whether the answer and the report end up in one ask or two, then follows the take's
    speed — the recorded cassette and the replay disagreed on exactly that (#1083).

    Holding the lock across the check and the commit is what makes the wait decisive: no wake
    can start in between and fold a record the commit has not written yet. The check itself
    never holds the lock while it waits, or the wake that must consume a due record could
    never start. Bounded, so work that never settles names itself instead of hanging the night.

    A due record nobody else will fold is folded here, under the lock: a change that arrives
    while a plan step holds the lock joins it (``JOINED_WAKE``), and that holder runs no wake
    at all, so the fold is owed to a later surface change this night never makes. Asking the
    question here fixes which commit is folded alone without leaving the record behind.
    """
    lock = core._command_lock(space)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + BARRIER_TIMEOUT

    async def not_settled(*, lock_wait: bool = False) -> AssertionError:
        waited = "the command lock" if lock_wait else "work that never settled"
        awaiting = await _open_work(core, space) + await _due_wakes(core, space)
        return AssertionError(f"an answer waited for {waited}: {awaiting}")

    while True:
        # Checked before every pass, including a fold that committed a record of its own:
        # work that never settles must name itself here, not hang until the driver's timeout.
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise await not_settled()
        try:
            # The lock has a holder of its own (another outcome's ``run``, a plan step), so
            # the wait for it is bounded by the same deadline as the wait for the space.
            await asyncio.wait_for(lock.acquire(), timeout=remaining)
        except TimeoutError as exc:
            raise await not_settled(lock_wait=True) from exc
        try:
            if loop.time() >= deadline:
                raise await not_settled()
            owed = await _open_work(core, space)
            if not owed:
                due = await _due_wakes(core, space)
                if not due:
                    return await run()
                handled = await core._wake.run(space, trigger=surface)
                assert handled is None or not (
                    handled.dispatches() or handled.released or handled.continuations()
                ), f"the pin folded work only the Runtime can finish: {handled}"
                continue
        finally:
            lock.release()
        await asyncio.sleep(0.01)


class _SurfaceVersions:
    """The last surface version each core named.

    Keyed by core, not by space: the record take and the replay take use the same space names,
    and a replay that borrowed the record's last version would attribute its fold to a surface
    change it never made (#1083).
    """

    def __init__(self) -> None:
        self._seen: weakref.WeakKeyDictionary[Any, dict[str, int]] = weakref.WeakKeyDictionary()

    def record(self, core: Any, space: str, version: int) -> None:
        self._seen.setdefault(core, {})[space] = version

    def name(self, core: Any, space: str) -> str:
        return f"surface:{self._seen.setdefault(core, {}).get(space, 0)}"


def _pin_wake_quiescence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the report land before the answer on both takes (#1083).

    A dispatch is issued, then reports: one wake record for the report, one for the answer's
    ``command.outcome``. A wake folds whatever is due when it runs, so the same night can be
    folded as one ask (the answer and the report together) or as two, whichever commit the
    take's speed lets a wake reach first — the record take's cassette writes and the replay's
    hits once settled this differently, so one take recorded a merged ask the other never made.

    The answer is held between wakes, checked and committed under the command lock so no wake
    can start in between: it commits once its dispatch is closed and no wake record is due, so
    the report is already folded alone when the answer's own wake asks its question alone.

    The scheduler, the wake loop and the cassette's strict matching are left unchanged; only
    the order of these commits is fixed. ``versions`` remembers the last surface version *each
    core* named, so a fold asked for here is named the way that take's next surface change
    would be: the replay must never borrow a version only the record take reached.
    """
    original_route = EpistemicCore._route
    versions = _SurfaceVersions()

    async def pinned_route(self: Any, trigger: Any, profile: Any, *, on_delta: Any = None) -> Any:
        run = partial(original_route, self, trigger, profile, on_delta=on_delta)
        if isinstance(trigger, SurfaceChangedTrigger):
            versions.record(self, trigger.space, trigger.version)
            return await run()
        if isinstance(trigger, EventTrigger) and trigger.message.type == COMMAND_OUTCOME:
            return await _between_wakes(
                self, trigger.space, run, surface=versions.name(self, trigger.space)
            )
        return await run()

    monkeypatch.setattr(EpistemicCore, "_route", pinned_route)


class _GateState:
    """The facade's state view: the wake records a commit left due."""

    def __init__(self) -> None:
        self.due: list[Any] = []

    async def list(self, space: str, *, prefix: str) -> list[Any]:
        assert prefix == WAKE_PREFIX, prefix
        return list(self.due)


class _GateCommit:
    """The facade's work view: what the pins read before a wake."""

    def __init__(self) -> None:
        self.records: dict[str, Any] = {}
        self.state = _GateState()

    async def work(self, space: str) -> dict[str, Any]:
        return dict(self.records)


class _GateWake:
    """The facade's wake loop: folding a due record asks its question and consumes it."""

    def __init__(self, commit: _GateCommit) -> None:
        self._commit = commit
        self.folded: list[str] = []

    async def run(self, space: str, *, trigger: str) -> Any:
        self.folded.append(trigger)
        self._commit.state.due = []
        return None


class _GateCore:
    """A facade stand-in: the open work and due records the pins wait on."""

    def __init__(self) -> None:
        self._commit = _GateCommit()
        self._wake = _GateWake(self._commit)
        self._locks: dict[str, asyncio.Lock] = {}

    def _command_lock(self, space: str) -> asyncio.Lock:
        return self._locks.setdefault(space, asyncio.Lock())


def _dispatch(finished: bool) -> Any:
    """A dispatch work record, open until its report answers it."""
    return SimpleNamespace(id="0000000000MV9D2F6CQ1EVK6SD", kind="dispatch", finished=finished)


def _due(key: str) -> Any:
    """A wake record committed but not yet folded into a wake."""
    return SimpleNamespace(key=f"surface/wake/{key}", value={"kinds": ["mission_report"]})


def test_surface_versions_stay_with_the_core_that_named_them() -> None:
    """The replay never folds under a surface version only the record take reached (#1083)."""
    versions = _SurfaceVersions()
    record, replay = _GateCore(), _GateCore()
    versions.record(record, "me", 7)
    assert versions.name(record, "me") == "surface:7"
    assert versions.name(replay, "me") == "surface:0"


@pytest.mark.anyio
async def test_between_wakes_holds_an_answer_until_the_dispatch_reports() -> None:
    """An open dispatch keeps the answer out of the wake that will fold its report."""
    core = _GateCore()
    core._commit.records = {"d": _dispatch(finished=False)}
    ran = asyncio.Event()

    async def run() -> str:
        ran.set()
        return "committed"

    task = asyncio.create_task(_between_wakes(core, "me", run, surface="surface:1"))
    await asyncio.sleep(0.01)
    assert not ran.is_set()
    assert core._wake.folded == []
    core._commit.records = {"d": _dispatch(finished=True)}
    assert await asyncio.wait_for(task, timeout=BARRIER_TIMEOUT) == "committed"
    assert ran.is_set()


@pytest.mark.anyio
async def test_between_wakes_folds_a_record_no_surface_change_would() -> None:
    """A due record left by a joined change is folded here, not waited on forever."""
    core = _GateCore()
    core._commit.state.due = [_due("A")]
    ran = asyncio.Event()

    async def run() -> str:
        ran.set()
        return "committed"

    assert (
        await asyncio.wait_for(
            _between_wakes(core, "me", run, surface="surface:7"), timeout=BARRIER_TIMEOUT
        )
        == "committed"
    )
    assert core._wake.folded == ["surface:7"]
    assert ran.is_set()


@pytest.mark.anyio
async def test_between_wakes_holds_the_fold_while_a_dispatch_is_still_open() -> None:
    """The report is folded only once its own dispatch is closed: no reader sees it half-way."""
    core = _GateCore()
    core._commit.records = {"d": _dispatch(finished=False)}
    core._commit.state.due = [_due("A")]
    ran = asyncio.Event()

    async def run() -> str:
        ran.set()
        return "committed"

    task = asyncio.create_task(_between_wakes(core, "me", run, surface="surface:1"))
    await asyncio.sleep(0.01)
    assert not ran.is_set()
    assert core._wake.folded == []
    core._commit.records = {"d": _dispatch(finished=True)}
    assert await asyncio.wait_for(task, timeout=BARRIER_TIMEOUT) == "committed"
    assert core._wake.folded == ["surface:1"]
    assert ran.is_set()


class _StuckWake(_GateWake):
    """A wake loop that leaves the record it read due (work that never settles)."""

    async def run(self, space: str, *, trigger: str) -> Any:
        self.folded.append(trigger)
        return None


@pytest.mark.anyio
async def test_between_wakes_names_a_fold_that_never_settles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fold that leaves the record due names it, instead of spinning past the barrier (#1083)."""
    monkeypatch.setattr(sys.modules[__name__], "BARRIER_TIMEOUT", 0.05)
    core = _GateCore()
    core._wake = _StuckWake(core._commit)
    core._commit.state.due = [_due("A")]
    ran = asyncio.Event()

    async def run() -> str:
        ran.set()
        return "committed"

    with pytest.raises(AssertionError, match="never settled"):
        await asyncio.wait_for(_between_wakes(core, "me", run, surface="surface:7"), timeout=5.0)
    assert not ran.is_set()
    assert core._wake.folded


@pytest.mark.anyio
async def test_between_wakes_names_a_command_lock_that_never_comes_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock held past the barrier names itself, not the phase timeout (#1083)."""
    monkeypatch.setattr(sys.modules[__name__], "BARRIER_TIMEOUT", 0.05)
    core = _GateCore()
    lock = core._command_lock("me")
    await lock.acquire()
    ran = asyncio.Event()

    async def run() -> str:
        ran.set()
        return "committed"

    try:
        with pytest.raises(AssertionError, match="the command lock"):
            await asyncio.wait_for(
                _between_wakes(core, "me", run, surface="surface:1"), timeout=5.0
            )
    finally:
        lock.release()
    assert not ran.is_set()


@pytest.mark.anyio
async def test_between_wakes_runs_at_once_when_nothing_is_owed() -> None:
    """No dispatch and no due record: the answer does not wait (a quiet space is the usual case)."""

    async def run() -> str:
        return "committed"

    core = _GateCore()
    core._commit.records = {"c": SimpleNamespace(id="c", kind="command", finished=False)}
    assert await _between_wakes(core, "me", run, surface="surface:1") == "committed"
    assert core._wake.folded == []


def test_barrier_timeout_precedes_driver_phase_deadline() -> None:
    """A stalled barrier must diagnose failure before the driver cancels the phase."""
    assert 0 < BARRIER_TIMEOUT < FAST["phase_timeout"]


def _no_egress(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("a replay attempted live network, provider, CLI or sandbox egress")


def _fingerprint(content: str) -> str:
    """Hash request context; never put raw app or user content in CI logs."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _ask_trace(request: AskRequest, key: str) -> dict[str, Any]:
    """Capture the *actual* ReplayAgent key and ordered event/burst membership."""
    blocks = []
    event_ids: list[str] = []
    burst_ids: list[str] = []
    for block in request.context:
        blocks.append(
            {
                "label": block.label,
                "sha256": _fingerprint(block.content),
                "bytes": len(block.content.encode("utf-8")),
            }
        )
        if block.label not in {"EVENT", "EVENTS", "CHUNK"}:
            continue
        try:
            parsed = json.loads(block.content)
        except (TypeError, ValueError):
            continue
        members = parsed if isinstance(parsed, list) else [parsed]
        ids = [
            member["id"]
            for member in members
            if isinstance(member, dict) and isinstance(member.get("id"), str)
        ]
        event_ids.extend(ids)
        if block.label == "EVENTS":
            burst_ids.extend(ids)
    return {
        "task": request.task,
        "key": key,
        "instructions_sha256": _fingerprint(request.instructions),
        "question_sha256": _fingerprint(request.question),
        "context_sha256": _fingerprint(json.dumps(blocks, sort_keys=True)),
        "blocks": blocks,
        "event_ids": event_ids,
        "burst_ids": burst_ids,
        "miss": False,
    }


def _block_difference(
    miss: dict[str, Any], recorded: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The recorded ask of the same task closest to a miss, and which labels differ (#1083).

    A miss is otherwise only a key. Naming the block that moved turns the next one into a
    diagnosis without putting any prompt content in CI logs.
    """

    def blocks(row: dict[str, Any]) -> dict[str, str]:
        return {block["label"]: block["sha256"] for block in row["blocks"]}

    same = [row for row in recorded if row["task"] == miss["task"]]
    if not same:
        return None
    replay = blocks(miss)
    best = max(
        same,
        key=lambda row: sum(1 for label, sha in blocks(row).items() if replay.get(label) == sha),
    )
    record = blocks(best)
    return {
        "record_key": best["key"],
        "replay_key": miss["key"],
        "only_in_record": sorted(set(record) - set(replay)),
        "only_in_replay": sorted(set(replay) - set(record)),
        "different": sorted(
            label for label in set(record) & set(replay) if record[label] != replay[label]
        ),
    }


def _trace_diagnosis(traces: dict[str, list[dict[str, Any]]]) -> str:
    """The first miss and order difference, with neighbouring record/burst evidence."""
    recorded, replayed = traces["record"], traces["replay"]
    first_miss = next((row for row in replayed if row["miss"]), None)
    first_order = next(
        (
            {"index": index, "record": recorded[index], "replay": replayed[index]}
            for index in range(min(len(recorded), len(replayed)))
            if recorded[index]["key"] != replayed[index]["key"]
        ),
        None,
    )
    counterpart = (
        next((row for row in recorded if row["task"] == first_miss["task"]), None)
        if first_miss is not None
        else None
    )
    report = {
        "record_count": len(recorded),
        "replay_count": len(replayed),
        "first_replay_miss": first_miss,
        "first_replay_miss_blocks": (
            _block_difference(first_miss, recorded) if first_miss is not None else None
        ),
        "first_record_same_task": counterpart,
        "first_order_difference_not_necessarily_causal": first_order,
        "record_bursts": [row for row in recorded if row["burst_ids"]][:12],
        "replay_bursts": [row for row in replayed if row["burst_ids"]][:12],
    }
    return json.dumps(report, ensure_ascii=False, sort_keys=True)


def test_ask_trace_reports_burst_membership_without_context_content() -> None:
    """Diagnostics keep member order and do not leak private content into CI."""
    request = AskRequest(
        task="ingest.burst_jurisdiction",
        instructions="private instructions",
        question="private question",
        shape=TextShape(),
        context=(
            ContextBlock(
                label="EVENTS",
                content='[{"id":"event-2","summary":"secret"},{"id":"event-1"}]',
            ),
        ),
    )
    snapshot = _ask_trace(request, "actual-cassette-key")
    assert snapshot["key"] == "actual-cassette-key"
    assert snapshot["event_ids"] == ["event-2", "event-1"]
    assert snapshot["burst_ids"] == ["event-2", "event-1"]
    assert "secret" not in json.dumps(snapshot)
    assert "private" not in json.dumps(snapshot)


def test_trace_diagnosis_names_the_block_that_moved() -> None:
    """A miss reports which block differs, not just its key (#1083)."""

    def ask(key: str, *, woke_by: str, extra: str | None = None) -> dict[str, Any]:
        blocks = [
            {"label": "TOOLS", "sha256": "tools"},
            {"label": "WOKE_BY", "sha256": woke_by},
            {"label": "NOW", "sha256": "now"},
        ]
        if extra is not None:
            blocks.append({"label": "ASKED", "sha256": extra})
        return {"task": "command.decide", "key": key, "blocks": blocks, "miss": False}

    recorded = [ask("recorded", woke_by="a"), ask("other", woke_by="z", extra="x")]
    miss = {**ask("replayed", woke_by="b"), "miss": True}
    assert _block_difference(miss, recorded) == {
        "record_key": "recorded",
        "replay_key": "replayed",
        "only_in_record": [],
        "only_in_replay": [],
        "different": ["WOKE_BY"],
    }
    assert _block_difference(miss, []) is None


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["s1", "s2"])
async def test_four_app_soak_history_parallel_dispatch_outcomes_replay_exactly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    """Two independent default-path SQLite takes reproduce the entire nightly story."""
    original_wire = bootstrap._wire

    def wire(*args: Any, **kwargs: Any) -> Any:
        kwargs.setdefault("clock", lambda: AT)
        return original_wire(*args, **kwargs)

    monkeypatch.setattr(bootstrap, "_wire", wire)
    monkeypatch.setattr(bootstrap, "_utcnow", lambda: AT)
    monkeypatch.setattr(imports, "_now", lambda: AT)
    monkeypatch.setattr(driver, "datetime", _FixedDatetime)

    # Observe the real key function immediately before cassette lookup, including misses.
    # This changes neither the ReplayAgent result nor the strict no-egress replay gate.
    original_ask = ReplayAgent.ask
    traces: dict[str, list[dict[str, Any]]] = {"record": [], "replay": []}

    async def traced_ask(self: ReplayAgent, request: AskRequest) -> Any:
        mode = self._cassette.mode
        row = _ask_trace(request, self._key(request))
        traces[mode].append(row)
        try:
            return await original_ask(self, request)
        except ReplayMiss:
            row["miss"] = True
            raise

    monkeypatch.setattr(ReplayAgent, "ask", traced_ask)

    _pin_transport_observation(monkeypatch)
    _pin_operation_ingress(monkeypatch)
    _pin_wake_quiescence(monkeypatch)
    groups = _pin_parallel_burst(monkeypatch)
    operation_ids = {message.id for message in scenario.operations(AT)}
    cassette = tmp_path / "night.cassette.json"
    config: dict[str, Any] = {
        "replay_policy": policy,
        "replay_engine_version": "soak-fake-engine-v1" if policy == "s1" else None,
        "agent_clear": ("health", "financial", "personal"),
    }

    async def take(directory: str, *, inference: str, agent: str) -> tuple[Any, ...]:
        ids = _ids()
        monkeypatch.setattr(bootstrap, "new_ulid", ids)
        monkeypatch.setattr(imports, "new_ulid", ids)
        # Transport observations use their own ULID factory; pin it separately so the
        # same app stream lifecycle has the same identity without consuming Core IDs.
        monkeypatch.setattr(liveness, "new_ulid", _ids(10_000))
        app = build(
            "default",
            data_dir=tmp_path / directory,
            agent=agent,
            inference=inference,
            cassette=cassette,
            synthetic=inference == "record",
            **config,
        )
        async with app.router.lifespan_context(app):
            observed = await driver.play(app, **FAST)
            messages = [
                m.model_dump(mode="json") for m in await v0.ledger_messages(app, scenario.SPACE)
            ]
            surface = await v0.records(app, "surface/entries/", scenario.SPACE)
            decisions = await v0.records(app, "decisions/", scenario.SPACE)
            dispatches = await v0.records(app, "dispatches/", scenario.SPACE)
            tally: dict[str, Any] = app.state.local.inference.__self__.snapshot()
        return observed, messages, surface, decisions, dispatches, tally

    monkeypatch.setattr(wiring, "FakeAgent", _scripted_fake)
    recorded = await take("record", inference="record", agent="fake")
    record_observed = recorded[0]
    assert len(groups) == 1, groups
    assert set(groups[0]) == operation_ids, groups
    assert not [check for check in run_checks(record_observed) if not check.ok]
    assert set(record_observed.phases) == {"history", "operations"}
    assert recorded[5]["live"]["asks"] > 0
    assert cassette.is_file()
    kinds = [entry.get("kind") for entry in record_observed.ledger]
    types = [entry.get("type") for entry in record_observed.ledger]
    assert {
        "import.started",
        "import.finished",
        "diet.meal_logged",
        "mail.message_sent",
        "workout.session_logged",
    } <= set(types)
    assert "dispatch" in kinds, "the night must exercise real mission dispatch and its result"
    commands = {
        entry["command_id"] for entry in record_observed.ledger if entry["kind"] == "command"
    }
    outcomes = {
        entry["command_id"] for entry in record_observed.ledger if entry["kind"] == "outcome"
    }
    assert commands, "the night must issue streamed commands"
    assert commands <= outcomes, "all streamed commands must receive outcomes"
    assert recorded[4], "dispatch state must be committed, not just proposed"

    # The replay has neither a live agent nor any path to a real network socket.
    for name in (
        "FakeAgent",
        "OpenAIAgent",
        "ClaudeCodeAgent",
        "CliAgent",
        "check_agent_sandbox",
    ):
        monkeypatch.setattr(wiring, name, _no_egress)
    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, _no_egress)
    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, _no_egress)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", _no_egress)
    try:
        replayed = await take(
            "replay", inference="replay", agent="fake" if policy == "s1" else "openai"
        )
    except ReplayMiss:
        pytest.fail("unhandled ReplayMiss; " + _trace_diagnosis(traces))
    except ExceptionGroup:
        if any(row["miss"] for row in traces["replay"]):
            pytest.fail("wrapped ReplayMiss; " + _trace_diagnosis(traces))
        raise
    replay_observed = replayed[0]
    # The driver contains a failed ask as a phase problem, so a miss would otherwise reach this
    # assertion as "the phase did not finish" with its request context left unprinted (#1083).
    assert len(groups) == 2, (
        groups,
        replay_observed.phases,
        replay_observed.problems,
        _trace_diagnosis(traces) if any(row["miss"] for row in traces["replay"]) else "",
    )
    assert set(groups[1]) == operation_ids, groups
    failed = [check for check in run_checks(replay_observed) if not check.ok]
    assert not failed, f"{failed!r}; replay trace: {_trace_diagnosis(traces)}"
    assert not any(row["miss"] for row in traces["replay"]), _trace_diagnosis(traces)
    assert set(replay_observed.phases) == {"history", "operations"}
    assert replayed[5]["live"]["asks"] == 0
    assert replayed[5]["hits"]["asks"] > 0
    # Production IDs may be allocated in a different order by independent lanes, so compare the
    # story: name each burst by the events it took in, prove every decision equal in content
    # before renaming its slot, then preserve every reference through all three comparisons.
    record_bursts = _burst_names(record_observed.ledger, recorded[3])
    replay_bursts = _burst_names(replay_observed.ledger, replayed[3])
    assert sorted(record_bursts.values()) == sorted(replay_bursts.values()), (
        "burst membership diverged: "
        f"record={sorted(record_bursts.values())} replay={sorted(replay_bursts.values())}"
    )
    recorded_rows = _name_bursts(record_observed.ledger, record_bursts)
    replayed_rows = _name_bursts(replay_observed.ledger, replay_bursts)
    id_map = _outcome_id_mapping(recorded_rows, replayed_rows)
    id_map = _state_id_mapping(
        _name_bursts(recorded[3], record_bursts),
        _name_bursts(replayed[3], replay_bursts),
        id_map,
    )
    recorded_ledger = _without_scheduling(recorded_rows)
    replayed_ledger = _rekey_outcomes(_without_scheduling(replayed_rows), id_map)
    assert _bag(recorded_ledger, tap=True) == _bag(replayed_ledger, tap=True), _bag_difference(
        recorded_ledger, replayed_ledger, tap=True
    )
    recovered_messages = _name_bursts(recorded[1], record_bursts)
    replayed_messages = _name_bursts(_rekey_outcomes(replayed[1], id_map), replay_bursts)
    status_map = _dispatch_status_id_mapping(recovered_messages, replayed_messages)
    replayed_message_ledger = _rekey_dispatch_status_messages(replayed_messages, status_map)
    assert _bag(recovered_messages) == _bag(replayed_message_ledger), (
        "durable message ledger diverged: "
        + _bag_difference(recovered_messages, replayed_message_ledger)
    )
    for label, rec, rep in zip(
        ("surface", "decisions", "dispatches"), recorded[2:5], replayed[2:5], strict=True
    ):
        rec = _name_bursts(_canon(rec), record_bursts)
        rep = _name_bursts(_canon(rep), replay_bursts)
        if label == "decisions":
            # A scheduling NOOP keeps the slot it took, not the ID: drop it before renaming,
            # or its slot collides with the decision the rename moved into it (#1083).
            rec = _without_scheduling_records(rec)
            rep = _without_scheduling_records(rep)
        # A dispatch, a plan step or a surface entry can name the decision that made it, so
        # every dump is rekeyed: only `decision_id` fields and `decisions/<id>` keys move.
        rep = _rekey_outcomes(rep, id_map)
        if rec != rep:
            raise AssertionError(
                f"{label} state diverged between isolated cores: "
                + _bag_difference(
                    [{"key": key, "value": value} for key, value in rec.items()],
                    [{"key": key, "value": value} for key, value in rep.items()],
                )
            )
