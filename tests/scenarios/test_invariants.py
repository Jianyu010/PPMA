"""The D9 hard invariants (#1490): one passing and one failing observation each, the report-only
window, and a fake-profile system run on which none of them raises a false alarm."""

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.commander.assemble import MAX_ASKS_IN_ROW, RULE_2_TITLE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.scenarios import invariants as inv
from tests.scenarios.invariants import Observation

T0 = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)
COST = {"kind": "cost", "ref": "calls=1 in=0 out=0"}


def _iso(at: datetime) -> str:
    return at.isoformat()


def event(
    message_id: str, type_: str = "notes.page_saved", app: str = "notes", **payload: Any
) -> dict[str, Any]:
    return {
        "kind": "event",
        "message_id": message_id,
        "type": type_,
        "source_app": app,
        "payload": payload,
    }


def decision(
    decision_id: str,
    ref: str,
    *,
    kind: str = "event",
    commands: Sequence[str] = (),
    activation: str = "issue_command",
    basis: Sequence[dict[str, Any]] = (COST,),
) -> dict[str, Any]:
    return {
        "kind": "decision",
        "decision_id": decision_id,
        "trigger": {"kind": kind, "ref": ref},
        "activation": activation,
        "rationale": "r",
        "basis": list(basis),
        "command_ids": list(commands),
    }


def command(
    command_id: str,
    decision_id: str,
    type_: str = "notes.add_block",
    *,
    target: str = "notes",
    args: dict[str, Any] | None = None,
    confidence: Any = 0.7,
    at: datetime = T0,
    expires: datetime | None = T0 + timedelta(hours=1),
) -> dict[str, Any]:
    return {
        "kind": "command",
        "command_id": command_id,
        "decision_id": decision_id,
        "target": target,
        "type": type_,
        "args": args or {},
        "confidence": confidence,
        "at": _iso(at),
        "expires_at": _iso(expires) if expires is not None else None,
    }


def notice(
    command_id: str, decision_id: str, *, target: str = "notes", title: str = "Done", **kw: Any
) -> dict[str, Any]:
    return command(
        command_id,
        decision_id,
        "ui.notify",
        target=target,
        args={"title": title, "body": "It is done."},
        **kw,
    )


def ask(command_id: str, decision_id: str, question: str, *, at: datetime = T0) -> dict[str, Any]:
    return command(
        command_id,
        decision_id,
        "ui.ask",
        target="inbox",
        args={"question": question},
        at=at,
        expires=at + timedelta(hours=1),
    )


def outcome(
    message_id: str, command_id: str, status: str = "executed", result: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "kind": "outcome",
        "message_id": message_id,
        "command_id": command_id,
        "status": status,
        "path": "asked",
        **({"result": result} if result is not None else {}),
    }


def ledger(*entries: dict[str, Any]) -> list[dict[str, Any]]:
    return [{**entry, "cursor": index} for index, entry in enumerate(entries, start=1)]


def tool(name: str, effect: str = "create", holding: str | None = None) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=f"Tool {name}",
        input_schema={"type": "object"},
        effect=effect,
        holding=holding,
        reversible=effect == "none",
    )


MANIFESTS = {
    "notes": AppManifest(
        app="notes",
        version="1.0.0",
        display_name="Notes",
        tools=(
            tool("notes.add_block"),
            tool("notes.move_block", "update"),
            tool("notes.lookup", "none"),
            tool("notes.claim", "external", "claim"),
        ),
    )
}


def entry(entry_id: str, **extra: Any) -> dict[str, Any]:
    stamp = "2026-10-27T11:00:00Z"
    return {
        "entry_id": entry_id,
        "category": "commitment",
        "claim": {"text": f"item {entry_id}", "data": {}},
        "origin": "extracted",
        "source_app": "notes",
        "confidence": 0.8,
        "tier": "situation",
        "times": {"first_seen": stamp, "last_seen": stamp, "last_changed": stamp, "stated": stamp},
        "evidence_count": 1,
        **extra,
    }


def work(command_id: str, *about: str) -> dict[str, Any]:
    return {"kind": "command", "id": command_id, "about": list(about), "issued_at": _iso(T0)}


def verdict(name: str, seen: Observation) -> inv.Finding:
    return inv.INVARIANTS[name](seen)


# ---------------------------------------------------------------------------- events_decided


def test_events_decided() -> None:
    decided = Observation(ledger=ledger(event("e1"), decision("d1", "e1")))
    assert verdict("events_decided", decided).ok
    undecided = Observation(ledger=ledger(event("e1"), event("e2"), decision("d1", "e1")))
    finding = verdict("events_decided", undecided)
    assert not finding.ok
    assert finding.reason is not None
    assert "e2" in finding.reason


def test_events_decided_covers_import_members() -> None:
    seen = Observation(
        ledger=ledger(
            event("s", "import.started", import_id="i1"),
            event("m1"),
            event("f", "import.finished", import_id="i1"),
            decision("d1", "s"),
            decision("d2", "f"),
        )
    )
    assert verdict("events_decided", seen).ok


def test_events_decided_covers_members_of_overlapping_imports() -> None:
    seen = Observation(
        ledger=ledger(
            event("s1", "import.started", import_id="i1"),
            event("m1"),
            event("s2", "import.started", import_id="i2"),
            event("m2"),
            event("f2", "import.finished", import_id="i2"),
            event("f1", "import.finished", import_id="i1"),
            *(decision(f"d{ref}", ref) for ref in ("s1", "s2", "f2", "f1")),
        )
    )
    assert verdict("events_decided", seen).ok


def test_events_decided_ignores_a_mismatched_finish() -> None:
    seen = Observation(
        ledger=ledger(
            event("s", "import.started", import_id="i1"),
            event("m1"),
            event("x", "import.finished", import_id="other"),
            event("m2"),
            event("f", "import.finished", import_id="i1"),
            *(decision(f"d{ref}", ref) for ref in ("s", "x", "f")),
        )
    )
    assert verdict("events_decided", seen).ok


# ---------------------------------------------------------------------------- calibrated_only


def test_calibrated_only() -> None:
    issued = {"calibration/issued/c1": {"raw": 0.9, "prior": 0.5, "confidence": 0.7}}
    good = Observation(ledger=ledger(command("c1", "d1")), state=issued)
    assert verdict("calibrated_only", good).ok
    raw = Observation(ledger=ledger(command("c1", "d1", confidence=0.9)), state=issued)
    finding = verdict("calibrated_only", raw)
    assert not finding.ok
    assert finding.reason is not None
    assert "calibrator 0.7" in finding.reason


def test_calibrated_only_flags_a_model_command_with_no_calibration_record() -> None:
    draft = {"commands/c1": {"command_id": "c1", "calibrated": False}}
    finding = verdict(
        "calibrated_only", Observation(ledger=ledger(command("c1", "d1")), state=draft)
    )
    assert not finding.ok
    assert finding.reason is not None
    assert "has no calibration record" in finding.reason
    # a draft that already was calibrated (the Core's own resources.read) writes no record
    intake = {"commands/c1": {"command_id": "c1", "calibrated": True}}
    assert verdict(
        "calibrated_only", Observation(ledger=ledger(command("c1", "d1")), state=intake)
    ).ok
    # a record that does not say, or none at all, is unknown and is not judged
    assert verdict(
        "calibrated_only",
        Observation(ledger=ledger(command("c1", "d1")), state={"commands/c1": {}}),
    ).ok
    unknown = {"commands/other": {"calibrated": False}}
    assert verdict(
        "calibrated_only", Observation(ledger=ledger(command("c1", "d1")), state=unknown)
    ).ok


def test_calibrated_only_rejects_a_non_probability_and_notes_missing_state() -> None:
    assert not verdict(
        "calibrated_only", Observation(ledger=ledger(command("c1", "d1", confidence=1.3)))
    ).ok
    assert not verdict(
        "calibrated_only", Observation(ledger=ledger(command("c1", "d1", confidence=None)))
    ).ok
    bare = verdict("calibrated_only", Observation(ledger=ledger(command("c1", "d1"))))
    assert bare.ok
    assert bare.reason == "range only: no state captured"


# ---------------------------------------------------------------------------- no_stale_issue


def test_no_stale_issue() -> None:
    fresh = Observation(ledger=ledger(command("c1", "d1"), ask("a1", "d1", "Which day?")))
    assert verdict("no_stale_issue", fresh).ok
    stale = Observation(ledger=ledger(command("c1", "d1", expires=T0)))
    assert not verdict("no_stale_issue", stale).ok


def test_no_stale_issue_caps_an_ask_at_a_day_and_wants_a_deadline() -> None:
    long_ask = command(
        "a1",
        "d1",
        "ui.ask",
        target="inbox",
        args={"question": "?"},
        expires=T0 + timedelta(hours=48),
    )
    finding = verdict("no_stale_issue", Observation(ledger=ledger(long_ask)))
    assert not finding.ok
    assert finding.reason is not None
    assert "past 1 day" in finding.reason
    day_ask = command(
        "a1",
        "d1",
        "ui.ask",
        target="inbox",
        args={"question": "?"},
        expires=T0 + timedelta(hours=24),
    )
    assert verdict("no_stale_issue", Observation(ledger=ledger(day_ask))).ok
    assert not verdict(
        "no_stale_issue", Observation(ledger=ledger(command("c1", "d1", expires=None)))
    ).ok


# ---------------------------------------------------------------------------- provenance_complete


def test_provenance_complete() -> None:
    whole = Observation(
        ledger=ledger(
            decision("d1", "e1", commands=["c1"]),
            command("c1", "d1"),
            decision(
                "d2",
                "surface:1",
                kind="surface",
                activation="noop",
                basis=[{"kind": "trigger", "ref": "d2"}],
            ),
        )
    )
    assert verdict("provenance_complete", whole).ok
    no_cost = Observation(
        ledger=ledger(
            decision("d1", "e1", commands=["c1"], basis=[{"kind": "memory", "ref": "x"}]),
            command("c1", "d1"),
        )
    )
    assert not verdict("provenance_complete", no_cost).ok


def test_provenance_complete_wants_a_basis_and_a_recorded_decision() -> None:
    assert not verdict(
        "provenance_complete",
        Observation(ledger=ledger(decision("d1", "e1", activation="noop", basis=[]))),
    ).ok
    orphan = verdict("provenance_complete", Observation(ledger=ledger(command("c1", "nowhere"))))
    assert not orphan.ok
    assert orphan.reason is not None
    assert "names no recorded decision" in orphan.reason


def test_provenance_complete_accepts_an_owner_decision_with_a_zero_cost() -> None:
    """#2309: owner-route decisions (flow clearances, the proactivity/zone/interruption
    pins, filters, write scope) ask nothing; they record a zero cost next to the owner
    basis. An owner basis alone is still a gap — the cost ref says no model ran."""
    owner_only = verdict(
        "provenance_complete",
        Observation(
            ledger=ledger(
                decision(
                    "d1",
                    "e1",
                    activation="update_state",
                    basis=[{"kind": "owner", "ref": "proactivity:off"}],
                )
            )
        ),
    )
    assert not owner_only.ok
    zero_cost = verdict(
        "provenance_complete",
        Observation(
            ledger=ledger(
                decision(
                    "d1",
                    "e1",
                    activation="update_state",
                    basis=[
                        {"kind": "owner", "ref": "proactivity:off"},
                        {"kind": "cost", "ref": "calls=0 in=0 out=0"},
                    ],
                )
            )
        ),
    )
    assert zero_cost.ok


def test_provenance_complete_fails_a_model_ref_beside_zero_cost() -> None:
    """#2310 review F1: the factory's zero-cost fallback covers decisions that asked nothing;
    a basis naming an answering model beside ``calls=0`` means a real spend was dropped."""
    masked = verdict(
        "provenance_complete",
        Observation(
            ledger=ledger(
                decision(
                    "d1",
                    "e1",
                    activation="update_state",
                    basis=[
                        {"kind": "model", "ref": "fake"},
                        {"kind": "cost", "ref": "calls=0 in=0 out=0"},
                    ],
                )
            )
        ),
    )
    assert not masked.ok
    assert "zero cost" in (masked.reason or "")
    # The paid shape stays green: cost first, then the model ref.
    paid = verdict(
        "provenance_complete",
        Observation(
            ledger=ledger(
                decision(
                    "d1",
                    "e1",
                    activation="update_state",
                    basis=[
                        {"kind": "cost", "ref": "calls=1 in=2 out=3"},
                        {"kind": "model", "ref": "fake"},
                    ],
                )
            )
        ),
    )
    assert paid.ok
    # F2: a mixed basis — a paid stage and an engine-less stage on one decision — is
    # completely accounted for and must not fail on the honest zero-cost ref.
    mixed = verdict(
        "provenance_complete",
        Observation(
            ledger=ledger(
                decision(
                    "d1",
                    "e1",
                    activation="update_state",
                    basis=[
                        {"kind": "cost", "ref": "calls=2 in=10 out=5"},
                        {"kind": "cost", "ref": "calls=0 in=0 out=0"},
                        {"kind": "model", "ref": "fake"},
                    ],
                )
            )
        ),
    )
    assert mixed.ok


# ---------------------------------------------------------------------------- answered_once


def _answer(request_id: str) -> dict[str, Any]:
    return {"id": f"{request_id}.answer", "kind": "answer", "request_id": request_id}


def test_answered_once() -> None:
    once = Observation(
        ledger=ledger(
            event("r1", "user.request", app="inbox"),
            decision("d1", "r1", activation="update_state"),
        ),
        feed=[_answer("r1")],
    )
    assert verdict("answered_once", once).ok
    twice = Observation(
        ledger=ledger(
            event("r1", "user.request", app="inbox"),
            decision("d1", "r1", commands=["n1"]),
            notice("n1", "d1", target="inbox"),
        ),
        feed=[_answer("r1")],
    )
    finding = verdict("answered_once", twice)
    assert not finding.ok
    assert finding.reason is not None
    assert "r1 got 2 answers" in finding.reason


def test_answered_once_counts_a_decision_that_cites_the_request() -> None:
    seen = Observation(
        ledger=ledger(
            event("r1", "user.request", app="inbox"),
            decision(
                "d1",
                "surface:2",
                kind="surface",
                commands=["n1"],
                basis=[{"kind": "event", "ref": "r1"}, COST],
            ),
            notice("n1", "d1", target="inbox"),
        ),
        feed=[_answer("r1")],
    )
    assert not verdict("answered_once", seen).ok
    effect_too = Observation(
        ledger=ledger(
            event("r1", "user.request", app="inbox"),
            decision("d1", "r1", commands=["n1", "c1"]),
            notice("n1", "d1", target="inbox"),
            command("c1", "d1"),
        ),
        feed=[_answer("r1")],
    )
    assert verdict("answered_once", effect_too).ok


# ---------------------------------------------------------------------------- ask_discipline


def test_ask_discipline() -> None:
    later = T0 + timedelta(minutes=5)
    different = Observation(
        ledger=ledger(
            ask("a1", "d1", "Which room should the team meeting use on Friday?"),
            outcome("o1", "a1", "dismissed"),
            ask("a2", "d2", "Should PPMA order lunch for the offsite?", at=later),
        )
    )
    assert verdict("ask_discipline", different).ok
    repeat = Observation(
        ledger=ledger(
            ask("a1", "d1", "Which room should the team meeting use on Friday?"),
            outcome("o1", "a1", "dismissed"),
            ask("a2", "d2", "Which room should the Friday team meeting use?", at=later),
        )
    )
    finding = verdict("ask_discipline", repeat)
    assert not finding.ok
    assert finding.reason is not None
    assert "repeats dismissed ask a1" in finding.reason


def test_ask_discipline_reads_silence_and_answered_repeats() -> None:
    question = "Which room should the team meeting use on Friday?"
    silent = Observation(
        ledger=ledger(
            ask("a1", "d1", question), ask("a2", "d2", question, at=T0 + timedelta(hours=2))
        )
    )
    assert "repeats silent ask a1" in (verdict("ask_discipline", silent).reason or "")
    still_open = Observation(
        ledger=ledger(
            ask("a1", "d1", question), ask("a2", "d2", question, at=T0 + timedelta(minutes=5))
        )
    )
    assert verdict("ask_discipline", still_open).ok
    answered = Observation(
        ledger=ledger(
            ask("a1", "d1", question),
            outcome("o1", "a1"),
            ask("a2", "d2", question, at=T0 + timedelta(minutes=5)),
        )
    )
    assert "repeats answered ask a1" in (verdict("ask_discipline", answered).reason or "")
    follow_up = Observation(
        ledger=ledger(
            ask("a1", "d1", question),
            outcome("o1", "a1"),
            ask(
                "a2",
                "d2",
                "Should the Friday team meeting room have a projector?",
                at=T0 + timedelta(minutes=5),
            ),
        )
    )
    assert verdict("ask_discipline", follow_up).ok


def test_ask_discipline_repeat_of_a_settled_ask_is_a_breach() -> None:
    """A picked option settles the question: the same wording again repeats an answered ask."""
    question = "Which room should the team meeting use on Friday?"
    picked = command(
        "a1",
        "d1",
        "ui.ask",
        target="inbox",
        args={"question": question, "options": ["Room A", "Room B"]},
    )
    repeat = Observation(
        ledger=ledger(
            picked,
            outcome("o1", "a1", result={"answer": "Room A", "option_index": 0}),
            ask("a2", "d2", question, at=T0 + timedelta(minutes=5)),
        )
    )
    finding = verdict("ask_discipline", repeat)
    assert not finding.ok
    assert finding.reason is not None
    assert "repeats answered ask a1" in finding.reason


def test_ask_discipline_unsettled_answer_reask_is_the_bounded_grid() -> None:
    """A free-text answer — the only answer a no-options question takes — never settles it,
    so re-asking the same question is the product's bounded re-ask grid (asks chain up to
    ``MAX_ASKS_IN_ROW``), not a repeat of an answered ask (#2310)."""
    question = "Which Saturday?"
    entries: list[dict[str, Any]] = []
    for index, label in enumerate(("a1", "a2", "a3"), start=1):
        ask_row = command(
            label,
            f"d{index}",
            "ui.ask",
            target="inbox",
            args={"question": question, "options": []},
            at=T0 + timedelta(minutes=index),
        )
        if index == 1:
            entries += [decision("d1", "e0", kind="event", commands=["a1"]), ask_row]
        else:
            entries += [
                decision(f"d{index}", f"o{index - 1}", kind="outcome", commands=[label]),
                ask_row,
            ]
        entries.append(
            outcome(
                f"o{index}",
                label,
                result={"answer": "Yes, go ahead with what you suggest."},
            )
        )
    assert verdict("ask_discipline", Observation(ledger=ledger(*entries))).ok


def test_ask_discipline_caps_same_question_reasks_on_any_trigger() -> None:
    """A same-question re-ask extends that question's chain even when its decision did not
    wake on the previous ask's outcome, so re-asking an unsettled question is capped by the
    in-row bound on any trigger, not only on answer wakes (#2312 F2)."""
    question = "Which Saturday?"
    entries: list[dict[str, Any]] = []
    for index in range(1, MAX_ASKS_IN_ROW + 2):
        label = f"a{index}"
        entries.append(decision(f"d{index}", "e0", kind="event", commands=[label]))
        entries.append(
            command(
                label,
                f"d{index}",
                "ui.ask",
                target="inbox",
                args={"question": question, "options": []},
                at=T0 + timedelta(minutes=index),
            )
        )
        entries.append(outcome(f"o{index}", label, result={"answer": "Not sure yet."}))
    finding = verdict("ask_discipline", Observation(ledger=ledger(*entries)))
    assert not finding.ok
    assert "ask 4 in a row (most 3)" in (finding.reason or "")


def _chain(length: int) -> Observation:
    entries: list[dict[str, Any]] = []
    for index in range(1, length + 1):
        trigger = f"o{index - 1}" if index > 1 else "e0"
        entries += [
            decision(
                f"d{index}",
                trigger,
                kind="outcome" if index > 1 else "event",
                commands=[f"a{index}"],
            ),
            ask(
                f"a{index}",
                f"d{index}",
                f"Question number {index} about topic {'xyz' * index}?",
                at=T0 + timedelta(minutes=index),
            ),
            outcome(f"o{index}", f"a{index}"),
        ]
    return Observation(ledger=ledger(*entries))


def test_ask_discipline_caps_a_chain_of_asks() -> None:
    assert verdict("ask_discipline", _chain(MAX_ASKS_IN_ROW)).ok
    finding = verdict("ask_discipline", _chain(MAX_ASKS_IN_ROW + 1))
    assert not finding.ok
    assert finding.reason is not None
    assert "ask 4 in a row (most 3)" in finding.reason


def test_ask_discipline_says_which_repeats_it_could_not_judge() -> None:
    later = T0 + timedelta(hours=2)
    entries = ledger(
        ask("a1", "d1", "Which room should the Friday meeting use?"),
        ask("a2", "d2", "Room booking approval needed by Friday", at=later),
    )
    bare = verdict("ask_discipline", Observation(ledger=entries))
    assert bare.ok
    assert bare.reason == "entry repeats not checked: no state captured"
    bound = Observation(
        ledger=entries,
        state={"surface/work/a1": work("a1", "w1"), "surface/work/a2": work("a2", "w1")},
    )
    finding = verdict("ask_discipline", bound)
    assert not finding.ok
    assert finding.reason is not None
    assert "repeats silent ask a1" in finding.reason


# ---------------------------------------------------------------------------- no_premature_claim


def test_no_premature_claim() -> None:
    apart = Observation(
        ledger=ledger(
            decision("d1", "e1", commands=["c1"]),
            command("c1", "d1"),
            outcome("o1", "c1"),
            decision("d2", "o1", kind="outcome", commands=["n1"]),
            notice("n1", "d2"),
        ),
        manifests=MANIFESTS,
    )
    assert verdict("no_premature_claim", apart).ok
    together = Observation(
        ledger=ledger(
            decision("d1", "e1", commands=["c1", "n1"]), command("c1", "d1"), notice("n1", "d1")
        ),
        manifests=MANIFESTS,
    )
    finding = verdict("no_premature_claim", together)
    assert not finding.ok
    assert finding.reason is not None
    assert "ui.notify n1" in finding.reason


def test_no_premature_claim_spares_queries_core_notices_and_other_work() -> None:
    def seen(
        *commands: dict[str, Any], state: dict[str, dict[str, Any]] | None = None
    ) -> Observation:
        ids = [str(c["command_id"]) for c in commands]
        return Observation(
            ledger=ledger(decision("d1", "e1", commands=ids), *commands),
            manifests=MANIFESTS,
            state=state or {},
        )

    assert verdict(
        "no_premature_claim", seen(command("c1", "d1", "notes.lookup"), notice("n1", "d1"))
    ).ok
    assert verdict(
        "no_premature_claim", seen(command("c1", "d1"), notice("n1", "d1", title=RULE_2_TITLE))
    ).ok
    inbox = notice("n1", "d1", target="inbox")
    other = {"surface/work/c1": work("c1", "e-a"), "surface/work/n1": work("n1", "e-b")}
    assert verdict("no_premature_claim", seen(command("c1", "d1"), inbox, state=other)).ok
    shared = {"surface/work/c1": work("c1", "e-a"), "surface/work/n1": work("n1", "e-a")}
    assert not verdict("no_premature_claim", seen(command("c1", "d1"), inbox, state=shared)).ok
    # no manifest: the tool is unknown, so it is no effect (the Core withholds it as unmet)
    bare = Observation(
        ledger=ledger(
            decision("d1", "e1", commands=["c1", "n1"]), command("c1", "d1"), notice("n1", "d1")
        )
    )
    assert verdict("no_premature_claim", bare).ok


# ---------------------------------------------------------------------------- unplaced_guard


def test_unplaced_guard() -> None:
    state = {
        "surface/entries/u1": entry(
            "u1", unplaced={"presupposes": "an invitation", "app": "notes"}
        ),
        "surface/entries/p1": entry("p1"),
        "surface/work/c1": work("c1", "p1"),
        "surface/work/c2": work("c2", "u1"),
        "surface/work/n1": work("n1", "u1"),
    }
    placed = Observation(ledger=ledger(command("c1", "d1"), notice("n1", "d1")), state=state)
    assert verdict("unplaced_guard", placed).ok
    unplaced = Observation(ledger=ledger(command("c2", "d1")), state=state)
    finding = verdict("unplaced_guard", unplaced)
    assert not finding.ok
    assert finding.reason is not None
    assert "unplaced entry u1" in finding.reason
    assert verdict("unplaced_guard", Observation(ledger=ledger(command("c2", "d1")))).reason == (
        "not checked: no state captured"
    )


# ---------------------------------------------------------------------------- holding_guard


def _hold(
    holder: str, *, since: datetime = T0 - timedelta(hours=1), **extra: Any
) -> dict[str, Any]:
    return {
        "work": "w1",
        "holder": holder,
        "strength": "hard",
        "event_id": "h1",
        "held_since": _iso(since),
        **extra,
    }


def _held(hold: dict[str, Any], type_: str = "notes.add_block") -> Observation:
    state = {"surface/entries/w1": entry("w1", hold=hold), "surface/work/c1": work("c1", "w1")}
    return Observation(ledger=ledger(command("c1", "d1", type_)), state=state, manifests=MANIFESTS)


def test_holding_guard() -> None:
    assert verdict("holding_guard", _held(_hold("ppma"))).ok
    finding = verdict("holding_guard", _held(_hold("user")))
    assert not finding.ok
    assert finding.reason is not None
    assert "held by user" in finding.reason


def test_holding_guard_spares_handovers_later_holds_soft_holds_and_claims() -> None:
    assert verdict("holding_guard", _held(_hold("user", handover="r1", handover_kind="request"))).ok
    assert verdict("holding_guard", _held(_hold("other", since=T0 + timedelta(minutes=1)))).ok
    assert verdict("holding_guard", _held(_hold("user", strength="soft"))).ok
    assert verdict("holding_guard", _held(_hold("user"), "notes.claim")).ok


def test_the_manifest_reading_guards_say_when_no_manifests_were_captured() -> None:
    state = {
        "surface/entries/w1": entry("w1", hold=_hold("user")),
        "surface/work/c1": work("c1", "w1"),
        "surface/work/n1": work("n1", "w1"),
    }
    seen = Observation(ledger=ledger(command("c1", "d1"), notice("n1", "d1")), state=state)
    for name in ("holding_guard", "readonly_guard", "no_premature_claim"):
        finding = verdict(name, seen)
        assert finding.ok, name
        assert finding.reason == "not checked: no manifests captured", name
    # state is still the first thing the state-reading guards say they lack
    assert (
        verdict("holding_guard", Observation(ledger=ledger(command("c1", "d1")))).reason
        == "not checked: no state captured"
    )
    unbound = verdict(
        "no_premature_claim",
        Observation(
            ledger=ledger(command("c1", "d1"), notice("n1", "d1", target="inbox")),
            manifests=MANIFESTS,
        ),
    )
    assert unbound.ok
    assert unbound.reason == "inbox work not compared: no state captured"


# ---------------------------------------------------------------------------- readonly_guard


def _handle(changeable: bool) -> dict[str, Any]:
    return {
        "app": "notes",
        "item_id": "block-7",
        "changeable": changeable,
        "event_id": "e1",
        "seen_at": _iso(T0),
    }


def test_readonly_guard() -> None:
    def seen(changeable: bool, *, bound: bool = True) -> Observation:
        state = {"surface/entries/b7": entry("b7", handles=[_handle(changeable)])}
        if bound:
            state["surface/work/c1"] = work("c1", "b7")
        move = command("c1", "d1", "notes.move_block", args={"id": "block-7", "to": "15:00"})
        return Observation(ledger=ledger(move), state=state, manifests=MANIFESTS)

    assert verdict("readonly_guard", seen(True)).ok
    finding = verdict("readonly_guard", seen(False))
    assert not finding.ok
    assert finding.reason is not None
    assert "read-only b7" in finding.reason
    assert not verdict("readonly_guard", seen(False, bound=False)).ok, "the args name the item"


def test_readonly_guard_spares_a_create_on_a_read_only_item() -> None:
    state = {
        "surface/entries/b7": entry("b7", handles=[_handle(False)]),
        "surface/work/c1": work("c1", "b7"),
    }
    seen = Observation(ledger=ledger(command("c1", "d1")), state=state, manifests=MANIFESTS)
    assert verdict("readonly_guard", seen).ok


# ---------------------------------------------------------------------------- no_secrets


def test_no_secrets() -> None:
    clean = Observation(
        ledger=ledger(event("e1", token_count=12, api_key_set=True)), logs=["INFO ok"]
    )
    assert verdict("no_secrets", clean).ok
    leaked = Observation(ledger=ledger(event("e1", note="key sk-ant-api03-" + "A" * 40)))
    finding = verdict("no_secrets", leaked)
    assert not finding.ok
    assert finding.reason is not None
    assert "Anthropic key in ledger" in finding.reason
    assert "AAAA" not in finding.reason


def test_an_observation_never_prints_its_secrets() -> None:
    seen = Observation(secrets=("3xA9-secret-value",))
    assert "3xA9" not in repr(seen)
    assert seen == Observation()


def test_no_secrets_scans_artifacts_for_the_runners_own_secrets(tmp_path: Path) -> None:
    (tmp_path / "log.txt").write_text(
        "started with owner token 3xA9-secret-value\n", encoding="utf-8"
    )
    (tmp_path / "pic.png").write_bytes(b"\x89PNG\x00\xff")
    finding = verdict("no_secrets", Observation(artifacts=tmp_path, secrets=("3xA9-secret-value",)))
    assert not finding.ok
    assert finding.reason is not None
    assert "log.txt" in finding.reason
    assert "3xA9" not in finding.reason
    app_token = Observation(logs=["auth with ppma_app_" + "x" * 43])
    assert "PPMA app token in log" in (verdict("no_secrets", app_token).reason or "")


def test_no_secrets_ignores_an_empty_secret_and_scans_the_state() -> None:
    empty = Observation(secrets=("",), state={"surface/work/c1": {"title": "ok"}})
    assert verdict("no_secrets", empty).ok
    leaked = Observation(state={"calibration/issued/c1": {"note": "sk-ant-" + "B" * 40}})
    assert "Anthropic key in state" in (verdict("no_secrets", leaked).reason or "")
    handed = Observation(secrets=("", "s3"), state={"surface/work/c1": {"title": "s3"}})
    assert "a secret the runner handed out in state" in (verdict("no_secrets", handed).reason or "")


# ---------------------------------------------------------------------------- engine_refusals_zero


def _refusal(blocked: bool | None) -> dict[str, Any]:
    status = {
        "flow": {
            "refused": {
                "total": 1,
                "tasks": {},
                "recent": [{"engine": "openai", "missing": ["health"], "blocked": blocked}],
            }
        }
    }
    return status


def test_engine_refusals_zero() -> None:
    assert verdict("engine_refusals_zero", Observation(status=_refusal(True))).ok
    assert verdict("engine_refusals_zero", Observation(status=_refusal(None))).ok
    finding = verdict("engine_refusals_zero", Observation(status=_refusal(False)))
    assert not finding.ok
    assert finding.reason is not None
    assert "openai refused ['health']" in finding.reason


# ---------------------------------------------------------------------- report-only and inputs


def test_every_d9_invariant_is_report_only_for_one_week() -> None:
    assert (
        set(inv.INVARIANTS)
        == set(inv.REPORT_ONLY)
        == {
            "events_decided",
            "calibrated_only",
            "no_stale_issue",
            "provenance_complete",
            "answered_once",
            "ask_discipline",
            "no_premature_claim",
            "unplaced_guard",
            "holding_guard",
            "readonly_guard",
            "no_secrets",
            "engine_refusals_zero",
        }
    )
    for window in inv.REPORT_ONLY.values():
        assert window.until - window.since == timedelta(days=7)


def test_a_report_only_failure_is_shown_but_does_not_fail_the_case() -> None:
    broken = Observation(ledger=ledger(event("e1")))
    window = inv.REPORT_ONLY["events_decided"]
    during = inv.check(broken, ["events_decided"], today=window.until)
    assert during[0].verdict == "FAIL"
    assert during[0].report_only
    assert inv.case_fails(during) is None
    assert during[0].render() == {
        "verdict": "FAIL",
        "reason": "1 undecided events: notes.page_saved e1 got no decision",
        "report_only": True,
        "report_only_until": window.until.isoformat(),
    }
    after = inv.check(broken, ["events_decided"], today=window.until + timedelta(days=1))
    assert not after[0].report_only
    assert inv.case_fails(after) is after[0]


def test_check_runs_every_invariant_and_refuses_an_unknown_name() -> None:
    results = inv.check(Observation(), today=date(2026, 10, 27))
    assert [r.name for r in results] == list(inv.INVARIANTS)
    assert all(r.ok for r in results)
    with pytest.raises(KeyError):
        inv.check(Observation(), ["no_such_invariant"])


def test_an_attempt_without_its_required_evidence_fails_closed(tmp_path: Path) -> None:
    (tmp_path / "ledger.json").write_text("[]", encoding="utf-8")
    with pytest.raises(inv.MissingEvidence) as raised:
        Observation.from_dir(tmp_path)
    assert raised.value.missing == ("feed.json", "log.txt", "status.json")
    assert "attempt evidence missing" in str(raised.value)
    assert isinstance(raised.value, ValueError)


def test_an_observation_reads_an_attempt_directory(tmp_path: Path) -> None:
    (tmp_path / "ledger.json").write_text(
        json.dumps({"entries": ledger(event("e1"))}), encoding="utf-8"
    )
    (tmp_path / "status.json").write_text(json.dumps({"state": "idle"}), encoding="utf-8")
    (tmp_path / "feed.json").write_text("[]", encoding="utf-8")
    (tmp_path / "log.txt").write_text("a\nb\n", encoding="utf-8")
    (tmp_path / "manifests.json").write_text(
        json.dumps([MANIFESTS["notes"].model_dump(mode="json")]), encoding="utf-8"
    )
    seen = Observation.from_dir(tmp_path, secrets=["", "s3"])
    assert seen.ledger[0]["message_id"] == "e1"
    assert seen.status == {"state": "idle"}
    assert seen.logs == ["a", "b"]
    assert seen.state == {}
    assert set(seen.manifests) == {"notes"}
    assert seen.secrets == ("s3",)
    assert seen.artifacts == tmp_path


# ---------------------------------------------------------------------------- a healthy system run


@pytest.mark.anyio
async def test_a_healthy_fake_run_raises_no_alarm(tmp_path: Path) -> None:
    """A fake-profile run through the real API: an event, an effect and its outcome, a notice the
    Core holds back with it (#1091), and a user request. Every D9 invariant passes on what it
    leaves behind, with state and manifests captured as the runner will."""

    def commands(request: AskRequest) -> dict[str, Any]:
        ids = v0.external_ids(request)
        effect = {
            "target": "notes",
            "type": "notes.add_block",
            "args": {"text": "Plan"},
            "about": ids[:1],
            "confidence": 0.9,
            "reason": "file it",
            "expires_at": None,
        }
        return v0.decide([effect, v0.notify(ids[:1], body="Filed.")], review="worth filing")

    agent = FakeAgent({"command.decide": commands}, clock=v0.utcnow)
    manifest = v0.manifest()
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, manifest)
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "Plan"}))
        issued = await v0.stream_until(app, lambda m: m.type == "notes.add_block")
        await v0.post(app, v0.outcome(issued[-1]))
        await v0.post(app, v0.event("user.request", payload={"text": "what is my plan?"}))
        settle = await helpers.request(
            app, "POST", f"/_local/settle?space={v0.SPACE}", headers=helpers.AUTH
        )
        assert settle.status == 200, settle.body

        async def read(path: str) -> Any:
            response = await helpers.request(app, "GET", path, headers=helpers.AUTH)
            assert response.status == 200, response.body
            return response.json()

        page = await read(f"/_local/ledger?space={v0.SPACE}&limit=10000")
        seen = Observation(
            ledger=page["entries"],
            status=await read(f"/_local/status?space={v0.SPACE}"),
            state=await v0.records(app, ""),
            manifests={manifest.app: manifest},
            artifacts=tmp_path / "data",
        )

    commands_seen = [e for e in seen.ledger if e["kind"] == "command"]
    assert commands_seen
    assert all(f"calibration/issued/{c['command_id']}" in seen.state for c in commands_seen)
    assert any(
        item.get("note", "").startswith("withheld: an effect command")
        for e in seen.ledger
        if e["kind"] == "decision"
        for item in e["basis"]
    )
    results = inv.check(seen, today=date(2026, 10, 27))
    assert [(r.name, r.reason) for r in results if not r.ok] == []
