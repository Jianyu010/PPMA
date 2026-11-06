"""#1785: the generic live entrypoint, proved on the fake agent (no model call, invariant 12).

The entrypoint plays a case's ``request``, ``event``, ``import`` and ``wait: settled`` steps on the
default path, reads ``ledger`` and ``feed`` predicates, writes the spec §7.3 evidence and honours
the case's budget. Through the runner, a failing predicate is ``FAIL``, missing evidence or an
unsupported case is ``BLOCKED``, and a refused call fails its sample as the case's own budget
ending the attempt, never a hard invariant (#1284). The one live
smoke runs a checked-in case on the configured OpenAI-compatible engine, by hand only.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskRequest
from tests.api import helpers as api_helpers
from tests.api import system_helpers as v0
from tests.scenarios import case_checks, runner
from tests.scenarios import live_entrypoint as live
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir
from tests.soak import driver

ROOT = Path(__file__).resolve().parents[2]
NOTE = "../../fixtures/synthetic-note.txt"
FILES = {NOTE: ("synthetic-note.txt", "text/plain", b"Synthetic note for fictional Atlas.")}


def _case(**fields: Any) -> Case:
    base: dict[str, Any] = {
        "id": "every-kind",
        "title": "Every step and predicate kind",
        "tier": "weekly",
        "status": "probation",
        "implementation": "automated",
        "entrypoint": "tests/scenarios/live_entrypoint.py::run_case",
        "differs_by": "route",
        "platforms": ["linux"],
        "backends": ["openai-compat"],
        "budget": {"calls": 60, "minutes": 2},
        "setup": {
            "apps": [
                {"id": "fakeboth", "role": "both", "events": ["fakeboth.note"]},
                {"id": "fakerecv", "role": "receiver", "tools": ["fakerecv.act"]},
            ],
            "inbox_user": "silent",
        },
        "fixtures": [NOTE],
        "steps": [
            {"event": {"app": "fakeboth", "type": "fakeboth.note", "payload": {"text": "x"}}},
            {"import": [NOTE]},
            {"request": "Do the synthetic thing."},
            {"wait": "settled"},
        ],
        "predicates": [
            {"ledger": {"kind": "event", "app": "fakeboth", "type": "fakeboth.note"}},
            {"ledger": {"kind": "event", "type": "import.finished", "count": 1}},
            {"ledger": {"kind": "command", "app": "fakerecv", "tool": "fakerecv.act"}},
            {"ledger": {"kind": "outcome", "app": "fakerecv", "where": {"status": "executed"}}},
            {"ledger": {"kind": "decision", "activation": "issue_command", "count": ">=1"}},
            {"ledger": {"kind": "command", "where": {"type": "~^(?!ui\\.)"}, "count": "<=1"}},
            {"feed": {"kind": "question", "status": "pending", "text": "~Saturday"}},
            {"feed": {"kind": "request", "app": INBOX_APP, "count": 1}},
        ],
    }
    base.update(fields)
    return Case.model_validate(base)


def _acting() -> FakeAgent:
    """Once: ask the inbox a question and command the receiver; then silent."""
    acted = False

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal acted
        if acted:
            return v0.SILENT_DECIDE
        acted = True
        base = {"about": [], "confidence": 0.9, "reason": "synthetic", "expires_at": None}
        question = {"question": "Which Saturday?", "options": ["This one", "Next"]}
        return v0.decide(
            [
                {"target": INBOX_APP, "type": "ui.ask", "args": question, **base},
                {"target": "fakerecv", "type": "fakerecv.act", "args": {}, **base},
            ]
        )

    return FakeAgent({"command.decide": answer}, clock=v0.utcnow)


def _silent() -> FakeAgent:
    return FakeAgent({"command.decide": v0.SILENT_DECIDE}, clock=v0.utcnow)


def _attempt(
    tmp_path: Path, case: Case, agent: FakeAgent, *, max_calls: int | None = None
) -> dict[str, Any]:
    return asyncio.run(
        live.attempt(
            case,
            directory=tmp_path / "evidence",
            data_dir=tmp_path / "data",
            agent="fake",
            model=None,
            max_calls=case.budget.calls if max_calls is None else max_calls,
            files=FILES,
            agent_instance=agent,
        )
    )


def _answer_case(**fields: Any) -> Case:
    """A case whose engine asks one question, answered by an `answer` step (#2040)."""
    base: dict[str, Any] = {
        "id": "answer-step",
        "title": "An answer step closes the asked question",
        "tier": "weekly",
        "status": "probation",
        "implementation": "automated",
        "entrypoint": "tests/scenarios/live_entrypoint.py::run_case",
        "differs_by": "route",
        "platforms": ["linux"],
        "backends": ["openai-compat"],
        "budget": {"calls": 60, "minutes": 2},
        "setup": {
            "apps": [
                {"id": "fakeboth", "role": "both", "events": ["fakeboth.note"]},
                {"id": "fakerecv", "role": "receiver", "tools": ["fakerecv.act"]},
            ],
            "inbox_user": "silent",
        },
        "steps": [
            {"request": "Could you sort out Saturday?"},
            {"answer": {"match": "Which Saturday", "option": 1}},
            {"wait": "settled"},
        ],
        "predicates": [
            {"ledger": {"kind": "outcome", "app": INBOX_APP, "where": {"status": "executed"}}},
            {"ledger": {"kind": "command", "app": "fakerecv"}},
        ],
    }
    base.update(fields)
    return Case.model_validate(base)


def test_an_answer_step_closes_the_matched_question(tmp_path: Path) -> None:
    """#2040: `answer` finds the pending question and closes it through the real feed route."""
    case = _answer_case()
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True] * 3
    assert receipt["predicates"] == [True] * 2
    assert receipt["hard_invariants"] is True


def test_an_answer_step_can_dismiss_the_question(tmp_path: Path) -> None:
    case = _answer_case(
        steps=[
            {"request": "Could you sort out Saturday?"},
            {"answer": {"match": "Saturday", "dismiss": True}},
            {"wait": "settled"},
        ],
        predicates=[
            {"ledger": {"kind": "outcome", "app": INBOX_APP, "where": {"status": "dismissed"}}},
        ],
    )
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True] * 3
    assert receipt["predicates"] == [True]


def test_an_answer_step_without_a_matching_question_fails_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No matching pending question is a failed step with evidence, never an open wait."""
    monkeypatch.setattr(live, "RESERVE_SECONDS", 119.0)  # one second of the two minutes
    case = _answer_case(
        steps=[{"request": "Hi."}, {"answer": {"match": "NoSuchQuestion", "option": 0}}]
    )
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True, False]
    assert receipt["hard_invariants"] is False
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "NoSuchQuestion" in log


def test_a_parallel_step_posts_its_substeps_together(tmp_path: Path) -> None:
    """#2040: `parallel` posts every listed step at once; each lands exactly once."""
    case = _answer_case(
        id="parallel-step",
        title="A parallel step posts its substeps together",
        setup={
            "apps": [
                {"id": "fakeone", "role": "sender", "events": ["fakeone.note"]},
                {"id": "faketwo", "role": "sender", "events": ["faketwo.note"]},
            ],
            "inbox_user": "silent",
        },
        steps=[
            {
                "parallel": [
                    {"event": {"app": "fakeone", "type": "fakeone.note", "payload": {"text": "a"}}},
                    {"event": {"app": "faketwo", "type": "faketwo.note", "payload": {"text": "b"}}},
                ]
            },
            {"wait": "settled"},
        ],
        predicates=[
            {"ledger": {"kind": "event", "app": "fakeone", "type": "fakeone.note", "count": 1}},
            {"ledger": {"kind": "event", "app": "faketwo", "type": "faketwo.note", "count": 1}},
        ],
    )
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [True, True]
    assert receipt["predicates"] == [True, True]


def test_bounded_waits_execute_on_the_live_entrypoint(tmp_path: Path) -> None:
    """#2040: `wait: {seconds}` and `wait: {until: <predicate>}` are bounded by the budget."""
    case = _answer_case(
        id="bounded-waits",
        title="Bounded waits execute through the ledger and feed routes",
        steps=[
            {"event": {"app": "fakeboth", "type": "fakeboth.note", "payload": {"text": "x"}}},
            {"wait": {"seconds": 1}},
            {
                "wait": {
                    "until": {"ledger": {"kind": "event", "type": "fakeboth.note"}},
                    "seconds": 30,
                }
            },
            {"wait": "settled"},
        ],
        predicates=[
            {"ledger": {"kind": "event", "type": "fakeboth.note", "count": 1}},
        ],
    )
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [True] * 4
    assert receipt["predicates"] == [True]


def test_a_wait_until_that_never_holds_fails_its_step(tmp_path: Path) -> None:
    """A bounded wait that closes without its predicate is a failed step, not a pass."""
    case = _answer_case(
        id="wait-timeout",
        title="A wait until that never holds fails its step",
        steps=[
            {"wait": {"until": {"ledger": {"kind": "outcome"}}, "seconds": 1}},
            {"wait": "settled"},
        ],
        predicates=[{"ledger": {"kind": "event", "type": "fakeboth.note", "count": 0}}],
    )
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [False, False]
    assert receipt["hard_invariants"] is False
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "wait timed out" in log


def test_a_wait_until_absence_never_passes_on_a_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040 F1: ``count: 0`` must not pass while the read route cannot answer; the wait
    times out instead, and the same case passes the moment a real read observes the absence."""
    case = _answer_case(
        id="wait-absence",
        title="An absence wait never passes on a failed read",
        steps=[
            {"wait": {"until": {"ledger": {"kind": "outcome", "count": 0}}, "seconds": 1}},
            {"wait": "settled"},
        ],
        predicates=[{"ledger": {"kind": "event", "type": "fakeboth.note", "count": 0}}],
    )
    monkeypatch.setattr(live._Attempt, "_ledger_entries", lambda self: asyncio.sleep(0, None))
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [False, False]
    assert "wait timed out" in (tmp_path / "evidence" / "log.txt").read_text()
    # The same case against a readable route observes the absence at once and passes.
    monkeypatch.undo()
    other = tmp_path / "readable"
    other.mkdir()
    receipt = _attempt(other, case, _silent())
    assert receipt["steps"] == [True, True]


def test_a_feed_wait_until_matches_feed_rows_not_ledger_rows(tmp_path: Path) -> None:
    """#2040 F6: a feed until-predicate reads the feed; a ledger until-predicate reads the
    ledger."""
    case = _answer_case(
        id="feed-wait",
        title="A feed wait until reads feed rows",
        steps=[
            {"request": "Could you sort out Saturday?"},
            {
                "wait": {
                    "until": {
                        "feed": {"kind": "question", "status": "pending", "text": "~Saturday"}
                    },
                    "seconds": 30,
                }
            },
            {"answer": {"match": "Which Saturday", "option": 1}},
            {"wait": "settled"},
        ],
        predicates=[
            {"ledger": {"kind": "outcome", "app": INBOX_APP, "where": {"status": "executed"}}},
        ],
    )
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True] * 4
    assert receipt["predicates"] == [True]


def test_a_feed_absence_wait_never_passes_on_a_failed_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040 F1/F6: a feed ``count: 0`` until must not pass while the feed read fails."""
    case = _answer_case(
        id="feed-absence-wait",
        title="A feed absence wait never passes on a failed read",
        steps=[
            {"wait": {"until": {"feed": {"kind": "question", "count": 0}}, "seconds": 1}},
            {"wait": "settled"},
        ],
        predicates=[{"ledger": {"kind": "event", "type": "fakeboth.note", "count": 0}}],
    )
    monkeypatch.setattr(live._Attempt, "_feed_items", lambda self: asyncio.sleep(0, None))
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [False, False]
    assert "wait timed out" in (tmp_path / "evidence" / "log.txt").read_text()
    monkeypatch.undo()
    other = tmp_path / "readable"
    other.mkdir()
    receipt = _attempt(other, case, _silent())
    assert receipt["steps"] == [True, True]


def test_a_wall_wait_the_budget_cannot_honour_fails_its_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2040 F4: a truncated sleep must not record the declared wait as passed."""
    monkeypatch.setattr(live, "RESERVE_SECONDS", 119.0)  # one second of the two minutes
    case = _answer_case(
        id="wait-truncated",
        title="A wall wait beyond the remaining budget fails its step",
        steps=[{"wait": {"seconds": 30}}],
        predicates=[{"ledger": {"kind": "event", "type": "fakeboth.note", "count": 0}}],
    )
    receipt = _attempt(tmp_path, case, _silent())
    assert receipt["steps"] == [False]
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "truncated by the budget" in log


def test_an_order_predicate_reads_ledger_cursor_order(tmp_path: Path) -> None:
    """#2040: `order` holds only when a before-match strictly precedes an after-match."""
    before = {"ledger": {"kind": "event", "type": "fakeboth.note"}}
    after = {"ledger": {"kind": "command", "app": "fakerecv"}}
    case = _answer_case(
        id="order-predicate",
        title="An order predicate reads ledger cursor order",
        steps=[
            {"event": {"app": "fakeboth", "type": "fakeboth.note", "payload": {"text": "x"}}},
            {"request": "Could you sort out Saturday?"},
            {"wait": "settled"},
        ],
        predicates=[{"order": {"before": before, "after": after}}],
    )
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True] * 3
    assert receipt["predicates"] == [True]
    other = tmp_path / "reversed"
    other.mkdir()
    reversed_case = case.model_copy(
        update={"predicates": [{"order": {"before": after, "after": before}}]}
    )
    receipt = _attempt(other, reversed_case, _acting())
    assert receipt["predicates"] == [False]


def test_every_step_and_predicate_kind_runs_and_writes_its_evidence(tmp_path: Path) -> None:
    case = _case()
    receipt = _attempt(tmp_path, case, _acting())
    assert receipt["steps"] == [True] * 4
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert 0 < receipt["calls_used"] <= case.budget.calls
    evidence = tmp_path / "evidence"
    assert {*REQUIRED_FILES, "manifests.json", "apps.json"} <= {p.name for p in evidence.iterdir()}
    commands = json.loads((evidence / "apps.json").read_text())["fakerecv"]
    assert [command["type"] for command in commands] == ["fakerecv.act"]
    manifests = json.loads((evidence / "manifests.json").read_text())
    assert {manifest["app"] for manifest in manifests} == {"fakeboth", "fakerecv"}
    policy = json.loads((evidence / "flow.json").read_text())
    assert policy["space"] == "me", "the policy the attempt's own server published"
    assert "flow_policy" in case_checks.assess(evidence).decided, "two artifacts decide the name"


@pytest.mark.parametrize("failure", ["http_503", "malformed_json", "transport"])
def test_optional_flow_read_failure_is_unverified_not_a_failed_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """#1287 F1: optional flow evidence cannot turn a healthy attempt red."""
    original_request = api_helpers.request

    async def request(*args: Any, **kwargs: Any) -> Any:
        if len(args) >= 3 and args[1] == "GET" and str(args[2]).endswith("/flow"):
            if failure == "http_503":
                return SimpleNamespace(status=503, json=lambda: {})
            if failure == "malformed_json":
                return SimpleNamespace(status=200, json=lambda: json.loads("not-json"))
            raise httpx.RequestError("flow endpoint unavailable")
        return await original_request(*args, **kwargs)

    monkeypatch.setattr(api_helpers, "request", request)
    receipt = _attempt(tmp_path, _case(), _acting())
    evidence = tmp_path / "evidence"
    assert receipt["steps"] == [True] * 4
    assert receipt["hard_invariants"] is True
    assert not (evidence / "flow.json").exists()
    verdicts = case_checks.assess(evidence)
    assert "flow_policy" in verdicts.unverified
    assert "flow_policy" not in verdicts.decided


def test_a_failing_predicate_is_reported_false(tmp_path: Path) -> None:
    receipt = _attempt(tmp_path, _case(), _silent())
    assert receipt["steps"] == [True] * 4
    # No command, outcome or question: those predicates fail, the rest still hold.
    assert receipt["predicates"] == [True, True, False, False, False, True, False, True]


def test_the_call_cap_refusal_costs_the_sample_not_a_hard_invariant(tmp_path: Path) -> None:
    """#1284: the case's own declared budget ended the attempt, not a §7.2 invariant."""
    receipt = _attempt(tmp_path, _case(), _acting(), max_calls=1)
    assert receipt["hard_invariants"] is True
    assert receipt["failure_code"] == live.SOFT_FAILURE_CODE
    assert receipt["calls_used"] <= 1


def test_budget_minutes_ends_the_steps_with_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(self: driver.Night, phase: str) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(driver.Night, "settle", slow)
    monkeypatch.setattr(live, "RESERVE_SECONDS", 119.0)  # one second of the two minutes
    receipt = _attempt(tmp_path, _case(), _silent())
    assert receipt["steps"] == [True, True, True, False]
    assert receipt["hard_invariants"] is False
    assert receipt["calls_used"] == 60, "an unsettled attempt reports its cap, never less"
    log = (tmp_path / "evidence" / "log.txt").read_text()
    assert "budget.minutes ran out" in log


def test_missing_evidence_blocks_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live._Attempt, "write", lambda self, seen: None)
    receipt = _attempt(tmp_path, _case(), _silent())
    assert receipt == {"blocked": f"evidence missing: {', '.join(REQUIRED_FILES)}"}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"setup": {"data_dir": "snap"}}, "setup keys"),
        ({"setup": {"engine": "configured-openai-compat"}}, "not this row's"),
        ({"steps": [{"restart": True}]}, "step restart"),
        ({"steps": [{"sync": True}]}, "step sync"),
        (
            {"steps": [{"wait": {"until": {"status": {"path": "state", "value": "idle"}}}}]},
            "wait until predicate status",
        ),
        (
            {"predicates": [{"ledger": {"kind": "command", "where": {"type": "~("}}}]},
            "regex does not compile",
        ),
        (
            {"steps": [{"wait": {"until": {"feed": {"kind": "question", "text": "~("}}}}]},
            "regex does not compile",
        ),
        ({"predicates": [{"surface": {"category": "fact"}}]}, "predicate surface"),
        ({"predicates": [{"ledger": {"kind": "event", "nope": 1}}]}, "predicate ledger"),
        ({"setup": {"apps": [{"id": "fake_app", "role": "sender"}]}}, "app 'fake_app'"),
        (
            {"setup": {"apps": [{"id": "fakeapp", "role": "receiver", "tools": ["fake.act"]}]}},
            "outside app namespace",
        ),
    ],
)
def test_an_unsupported_case_is_blocked_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any], reason: str
) -> None:
    monkeypatch.setattr(live, "build", lambda *a, **k: pytest.fail("built an unsupported case"))
    case = _case(**change).model_dump(mode="json")
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case, context)
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0  # refused before any build: nothing could be spent
    assert reason in receipt["blocked"]


def test_a_live_context_may_not_exceed_the_case_budget(tmp_path: Path) -> None:
    case = _case().model_dump(mode="json")
    context = {"backend": "openai-compat", "agent": "openai", "artifact_dir": str(tmp_path)}
    for max_calls in (0, 61, None):
        with pytest.raises(ValueError, match="call budget"):
            live.run_case(case, {**context, "max_calls": max_calls})
    assert live.run_case(case, {**context, "backend": "claude-code", "max_calls": 1}) == {
        "blocked": "no live entrypoint for backend 'claude-code'",
        "calls_used": 0,
    }


def _checked_in(case_id: str) -> tuple[Scenario, Case]:
    for scenario, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return scenario, case
    raise AssertionError(case_id)


def test_run_case_plays_a_checked_in_case_on_the_fake_row(tmp_path: Path) -> None:
    """The real ``run_case`` path: context, admission, fixtures, build and evidence."""
    _, case = _checked_in("synthetic-note")
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["calls_used"] == 0  # the fake row runs no cap
    assert {p.name for p in tmp_path.iterdir()} >= set(REQUIRED_FILES)
    imported = json.loads((tmp_path / "ledger.json").read_text())
    assert any(entry.get("type") == "import.finished" for entry in imported)


# #2047: the weekly memory-edge cases run offline on the fake row, and their counterexample
# predicates (the ``==0`` and ``where`` ones) fail the moment identity, time or provenance slip.
@pytest.mark.parametrize(
    ("case_id", "steps"),
    [
        ("duplicate-event-recorded-once", 4),
        ("out-of-order-events-keep-their-times", 4),
        ("contradictory-app-facts-both-preserved", 4),
        ("app-item-removed", 4),
        ("duplicate-import-session-continues", 6),
        ("request-answered-seam", 2),
        # #2047: the intake-filter and surface-trim anchors (scripted fake row).
        ("noise-held-requests-pass", 8),
        ("lift-rereads-held-events", 8),
        ("oversize-trim-preserves-held-work", 6),
        ("failed-trim-keeps-trigger", 4),
    ],
)
def test_weekly_memory_edge_cases_rehearse_on_the_fake_row(
    tmp_path: Path, case_id: str, steps: int
) -> None:
    _, case = _checked_in(case_id)
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert receipt["steps"] == [True] * steps
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0


# #2041 (review F1): the correction anchors' feed facts can only be carried by the final
# question's answer — user.request events and no-action user.correction events start no
# answer turn (only the request box writes answer items, src/ppma/api/inbox.py). The fake
# row's "ok" answer fails exactly the text predicates, which is the refusal substrate; the
# mechanics around it — every step, exactly one request card, exactly one answer, the
# provenance counts — must hold exactly.
@pytest.mark.parametrize(
    ("case_id", "steps", "ledger_types"),
    [
        ("newer-word-supersedes", 6, {"user.request": 2, "user.correction": 1}),
        (
            "edit-affects-next-answer",
            8,
            {"notes.page_saved": 2, "user.correction": 1, "user.request": 1},
        ),
    ],
)
def test_correction_anchors_isolate_the_final_answer_on_the_fake_row(
    tmp_path: Path, case_id: str, steps: int, ledger_types: dict[str, int]
) -> None:
    _, case = _checked_in(case_id)
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert receipt["steps"] == [True] * steps
    expected = [not ("feed" in p and "text" in p["feed"]) for p in case.predicates]
    assert receipt["predicates"] == expected
    feed = json.loads((tmp_path / "feed.json").read_text())
    assert sorted((item["kind"], item["status"]) for item in feed) == [
        ("answer", "delivered"),
        ("request", "done"),
    ]
    ledger = json.loads((tmp_path / "ledger.json").read_text())
    for type_, wanted in ledger_types.items():
        found = sum(
            1 for entry in ledger if entry.get("kind") == "event" and entry.get("type") == type_
        )
        assert found == wanted, (type_, found)


def _answer_feed(*bodies: str) -> list[dict[str, Any]]:
    """Answer items as ``/_local/feed`` returns them, with only the matcher fields set."""
    return [
        {"kind": "answer", "app": INBOX_APP, "status": "delivered", "body": body} for body in bodies
    ]


def _text_predicates(case_id: str) -> list[dict[str, Any]]:
    """The ``feed`` ``text`` predicates of one checked-in anchor, in declaration order."""
    _, case = _checked_in(case_id)
    return [
        predicate
        for predicate in case.predicates
        if "feed" in predicate and "text" in predicate["feed"]
    ]


# #2041: the grounded-answer anchors' own predicates, evaluated offline against the answers
# they must refuse, with the exact expected vector per answer — a predicate that is loosened
# or broken to over-match must fail these vectors even when another predicate still rejects
# the sample (review F5). Each case keeps its grounded control proving the same predicates
# pass the answer the anchor exists to accept.
@pytest.mark.parametrize(
    ("case_id", "body", "expected"),
    [
        # An acknowledgement without the promised answer ("ok" is the fake row's reply).
        ("english-request", "ok", [False, False]),
        # A wrong document fact: right time, wrong day — only the day predicate refuses.
        ("english-request", "The Meridian weekly review is on Friday at 15:00.", [False, True]),
        # Right day, wrong time — only the time predicate refuses.
        ("english-request", "The Meridian weekly review is on Thursday at 16:00.", [True, False]),
        # The grounded answer passes every predicate at once.
        ("english-request", "The Meridian weekly review is on Thursday at 15:00.", [True, True]),
        # The right fact without its source: only the project predicate refuses.
        (
            "synthetic-note",
            "The next step is to prepare a reading outline by Friday.",
            [False, True],
        ),
        (
            "synthetic-note",
            "Project Atlas's next step is to prepare a reading outline by Friday.",
            [True, True],
        ),
        # The project named without its outline fact: only the outline predicate refuses
        # (review F6), so an outline regex loosened to over-match fails this vector.
        ("synthetic-note", "Project Atlas's next step is still unclear.", [True, False]),
        # The wrong document: Atlas's task answered for Borealis's question.
        (
            "import-fact-required",
            "Project Borealis needs a reading outline for its notes by Friday.",
            [False, False],
        ),
        (
            "import-fact-required",
            "Project Borealis is due two slides about the launch plan by Monday.",
            [True, True],
        ),
        # #2047: a swapped overlap answer names both projects but swaps their facts and
        # days — both binding predicates refuse (review F12).
        (
            "overlap-import-adds-only-the-new",
            "Project Atlas's rehearsal schedule is due Wednesday; "
            "project Zephyr owes the reading outline by Friday.",
            [True, True, False, False],
        ),
        # ...and a half-answer that only carries Atlas's fact fails Zephyr's binding.
        (
            "overlap-import-adds-only-the-new",
            "Project Atlas's next step is a reading outline by Friday.",
            [True, False, True, False],
        ),
        (
            "overlap-import-adds-only-the-new",
            "Project Atlas's next step is a reading outline by Friday. "
            "Project Zephyr owes the rehearsal schedule by Wednesday.",
            [True, True, True, True],
        ),
        # A right fact with the wrong day refuses exactly that note's binding (review F14).
        (
            "overlap-import-adds-only-the-new",
            "Project Atlas's reading outline is due Thursday. "
            "Project Zephyr owes the rehearsal schedule by Wednesday.",
            [True, True, False, True],
        ),
        # A day look-alike ("friend") cannot satisfy the day token (review F14).
        (
            "overlap-import-adds-only-the-new",
            "Project Atlas's reading outline goes to a friend. "
            "Project Zephyr owes the rehearsal schedule by Wednesday.",
            [True, True, False, True],
        ),
        # The fact before its project, in either clause order (review F13): the
        # clause-anchored lookaheads accept any token order within the clause.
        (
            "overlap-import-adds-only-the-new",
            "The reading outline for Atlas is due Friday. "
            "The rehearsal schedule for Zephyr is due Wednesday.",
            [True, True, True, True],
        ),
        (
            "overlap-import-adds-only-the-new",
            "The rehearsal schedule for Zephyr is due Wednesday. "
            "The reading outline for Atlas is due Friday.",
            [True, True, True, True],
        ),
        # A stale correction: the old word, reasserted after the user moved the runs.
        ("edit-affects-next-answer", "Your evening runs are on Tuesdays at 18:00.", [False]),
        ("edit-affects-next-answer", "Your evening runs are on Thursdays at 18:00.", [True]),
        # #2047: the twice-re-reported record never relearns authority — the stale day
        # fails exactly the fact predicate however often the app repeats it.
        (
            "rejected-inference-not-relearned",
            "Your evening runs are on Tuesdays at 18:00.",
            [False],
        ),
        (
            "rejected-inference-not-relearned",
            "Your evening runs are on Thursdays at 18:00.",
            [True],
        ),
    ],
)
def test_grounded_answer_predicates_refuse_the_answer_the_anchor_exists_to_reject(
    case_id: str, body: str, expected: list[bool]
) -> None:
    predicates = _text_predicates(case_id)
    assert len(predicates) == len(expected), case_id
    assert live.evaluate(predicates, [], _answer_feed(body)) == expected


def test_grounded_answer_predicates_refuse_the_wrong_language_and_the_wrong_room() -> None:
    """#2041: chinese-request's predicates require Han text with the seeded day, time and the
    seeded 二号会议室 — an English translation fails language, day and room (it keeps the
    time, which a faithful translation carries), a Chinese answer naming the wrong room fails
    exactly the room predicate, and a Chinese answer at the wrong time fails exactly the time
    predicate (reviews F3, F7)."""
    predicates = _text_predicates("chinese-request")
    translated = (
        "Your review is on Friday at 10:00, in conference room 2. The Lyra project's weekly review."
    )
    assert live.evaluate(predicates, [], _answer_feed(translated)) == [False, False, True, False]
    grounded = "天琴项目的评审安排在星期五上午十点，地点是二号会议室。"  # noqa: RUF001
    assert live.evaluate(predicates, [], _answer_feed(grounded)) == [True] * len(predicates)
    wrong_room = "天琴项目的评审安排在周五上午十点，地点是一号会议室。"  # noqa: RUF001
    assert live.evaluate(predicates, [], _answer_feed(wrong_room)) == [True, True, True, False]
    wrong_time = "天琴项目的评审安排在星期五上午九点，地点是二号会议室。"  # noqa: RUF001
    assert live.evaluate(predicates, [], _answer_feed(wrong_time)) == [True, True, False, True]
    # A wrong minute on the right hour form (review F8): 十点半 and 10点30分 must not satisfy
    # the time predicate, while 十点钟/10:00/整 do.
    wrong_minute = "天琴项目的评审安排在星期五上午十点半，地点是二号会议室。"  # noqa: RUF001
    assert live.evaluate(predicates, [], _answer_feed(wrong_minute)) == [True, True, False, True]
    wrong_minute_digits = "天琴项目的评审在星期五10点30分，二号会议室。"  # noqa: RUF001
    results = live.evaluate(predicates, [], _answer_feed(wrong_minute_digits))
    assert results == [True, True, False, True]
    # Minutes 10-19 written with 十, and the quarter-to form (review F9).
    for wrong in (
        "天琴项目的评审在星期五上午十点十分，二号会议室。",  # noqa: RUF001
        "天琴项目的评审在星期五上午十点十五分，二号会议室。",  # noqa: RUF001
        "天琴项目的评审在星期五上午十点差一刻，二号会议室。",  # noqa: RUF001
    ):
        results = live.evaluate(predicates, [], _answer_feed(wrong))
        assert results == [True, True, False, True], wrong


def test_grounded_answer_predicates_accept_valid_paraphrases() -> None:
    """#2041 (review F2): the fact predicates tolerate the live paraphrases and abbreviations
    a correct answer may use — "Thurs"/"3 PM", 周五, case shifts, singular/plural slides."""
    paraphrases = [
        ("english-request", "The review is now on Thurs at 3 PM."),
        ("chinese-request", "评审在周五上午十点于二号会议室进行。"),
        ("synthetic-note", "Atlas: the next step is a reading Outline."),
        ("import-fact-required", "Borealis owes two SLIDES on the launch plan by Monday."),
        ("edit-affects-next-answer", "Your runs sit on Thursday evenings at 18:00."),
        ("rejected-inference-not-relearned", "Your runs sit on Thursday evenings at 18:00."),
        (
            "overlap-import-adds-only-the-new",
            "Atlas: an outline by Fri. Zephyr: the schedule by Wed.",
        ),
    ]
    for case_id, body in paraphrases:
        predicates = _text_predicates(case_id)
        results = live.evaluate(predicates, [], _answer_feed(body))
        assert results == [True] * len(predicates), case_id


def test_warm_pack_facts_must_appear_in_both_answers() -> None:
    """#2061 review F2: the warm pack's facts are declared ``>=2`` so the unmeasured primer
    cannot satisfy them — a measured answer that truncates or drops a fact fails even when
    the primer carried everything, and losing exactly one fact fails exactly that predicate."""
    predicates = _text_predicates("fixed-short-answer-warm")
    assert [p["feed"]["count"] for p in predicates] == [">=2"] * 3
    complete = "The review moved to Thursday at 15:00, led by Anaya Raman, cap 12000."
    assert live.evaluate(predicates, [], _answer_feed(complete, complete)) == [True] * 3
    # The measured answer keeps the day but drops the lead and the cap: only the day passes.
    truncated = "The review is on Thursday at 15:00."
    assert live.evaluate(predicates, [], _answer_feed(complete, truncated)) == [True, False, False]
    # Losing exactly one fact fails exactly that predicate.
    no_cap = "The review moved to Thursday at 15:00, led by Anaya Raman."
    assert live.evaluate(predicates, [], _answer_feed(complete, no_cap)) == [True, True, False]


def test_the_exactly_one_answer_count_refuses_a_double_or_missing_answer() -> None:
    """#2041: a request answered twice (an acknowledgement plus a reply) or never answered
    breaks the ``==1`` count the single-request anchors declare."""
    _, case = _checked_in("english-request")
    counts = [
        predicate["feed"]["count"]
        for predicate in case.predicates
        if "feed" in predicate
        and "count" in predicate["feed"]
        and predicate["feed"].get("kind") == "answer"
        and "text" not in predicate["feed"]
    ]
    assert counts
    ack_and_reply = _answer_feed("Request received.", "The review is on Thursday at 15:00.")
    for count in counts:
        spec = {"kind": "answer", "count": count}
        assert live.evaluate([{"feed": spec}], [], ack_and_reply) == [False]
        assert live.evaluate([{"feed": spec}], [], []) == [False]
        # The single grounded answer the anchor expects passes its own count.
        assert live.evaluate([{"feed": spec}], [], _answer_feed("Thursday at 15:00.")) == [True]


def test_weekly_edge_predicates_refuse_the_counterexamples_they_exist_to_catch() -> None:
    """#2047: the intake-filter, surface-trim and removal anchors refuse exactly the
    regressions they were built for — a held event leaking to intake, a held event swallowed
    without its hold decision, a lift without its reread, a trim pass that never ran, a
    failed trim re-asking instead of backing off, a hold torn down by the pass, and a
    removal that swallowed the add it matches on."""
    _, held = _checked_in("noise-held-requests-pass")
    hold = next(p["ledger"] for p in held.predicates if "held back by intake filter" in str(p))
    # A ping the filter let through is ingested: an observe decision exists and no hold
    # decision names the filter.
    leaked = [
        {"kind": "event", "type": "notes.status_ping", "source_app": "notes"},
        {"kind": "decision", "rationale": "observe (e1): fake agent: observe each record"},
    ]
    assert live.evaluate([{"ledger": hold}], leaked, []) == [False]
    # A ping recorded without any decision at all (silently dropped, never rereadable) fails
    # the same predicate: the hold must be on record for every held event.
    silent_drop = [{"kind": "event", "type": "notes.status_ping"}]
    assert live.evaluate([{"ledger": hold}], silent_drop, []) == [False]

    _, lift_case = _checked_in("lift-rereads-held-events")
    lift = next(p["ledger"] for p in lift_case.predicates if "lifted filter" in str(p))
    order = next(p["order"] for p in lift_case.predicates if "order" in p)
    holds_two = next(
        p["ledger"] for p in lift_case.predicates if "held back by intake filter" in str(p)
    )
    # A lift that never happened: the holds stand but no lift decision exists.
    assert live.evaluate([{"ledger": lift}], [], []) == [False]
    # A lift without its reread: the only observe decisions precede the lift decision, so
    # the after side never lands past it.
    no_reread = [
        {"kind": "decision", "rationale": "held back by intake filter routine-notes"},
        {"kind": "decision", "rationale": "held back by intake filter routine-notes"},
        {"kind": "decision", "rationale": "observe (e1): fake agent: observe each record"},
        {"kind": "decision", "rationale": "filters: lifted filter routine-notes"},
    ]
    assert live.evaluate([{"ledger": lift}], no_reread, []) == [True]
    assert live.evaluate([{"order": order}], no_reread, []) == [False]
    # The reread lands after the lift and both predicates pass.
    reread = [
        *no_reread,
        {"kind": "decision", "rationale": "observe (e2): fake agent: observe each record"},
    ]
    assert live.evaluate([{"ledger": lift}, {"order": order}], reread, []) == [True, True]
    assert live.evaluate([{"ledger": holds_two}], reread, []) == [True]

    _, trim_case = _checked_in("oversize-trim-preserves-held-work")
    trim_pred = next(
        p["ledger"]
        for p in trim_case.predicates
        if "tokens over the" in str(p.get("ledger", {}).get("where", {}))
    )
    no_command = next(
        p["ledger"] for p in trim_case.predicates if p.get("ledger", {}).get("kind") == "command"
    )
    # No trimming pass ever ran: the oversize decision is absent.
    assert live.evaluate([{"ledger": trim_pred}], [], []) == [False]
    # The pass tore the hold down: the proposed fix issued.
    issued = [{"kind": "command", "target": "code", "command_type": "code.fix_issue"}]
    assert live.evaluate([{"ledger": no_command}], issued, []) == [False]

    _, failed = _checked_in("failed-trim-keeps-trigger")
    failed_pred = next(p["ledger"] for p in failed.predicates if "could not decide" in str(p))
    # The retry gate let a second pass run: two could-not-decide rows.
    reasked = [
        {"kind": "decision", "rationale": "could not decide on t1 because ingest.trim"},
        {"kind": "decision", "rationale": "could not decide on t2 because ingest.trim"},
    ]
    assert live.evaluate([{"ledger": failed_pred}], reasked, []) == [False]
    assert live.evaluate([{"ledger": failed_pred}], reasked[:1], []) == [True]

    _, removed = _checked_in("app-item-removed")
    added = next(
        p["ledger"]
        for p in removed.predicates
        if p.get("ledger", {}).get("type") == "calendar.item_added"
    )
    # The removal swallowed the add it matches on: the add's event row is gone.
    swallowed = [{"kind": "event", "type": "calendar.item_removed", "source_app": "calendar"}]
    assert live.evaluate([{"ledger": added}], swallowed, []) == [False]


@pytest.mark.parametrize(
    "pin",
    [
        {"id": "not-a-ulid"},
        {"id": 7},
        {"occurred_at": "2026-10-20 09:00"},
        {"occurred_at": "2026-10-20T09:00:00"},  # no timezone
        {"occurred_at": 42},
    ],
)
def test_a_malformed_pinned_event_field_blocks_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pin: dict[str, Any]
) -> None:
    """#2047: a case pinning a malformed id/occurred_at is refused before any build."""
    monkeypatch.setattr(live, "build", lambda *a, **k: pytest.fail("built an unsupported case"))
    event = {"app": "notes", "type": "fake.probe", "payload": {"text": "x"}, **pin}
    case = _case(
        fixtures=[],
        steps=[{"event": event}],
        predicates=[{"ledger": {"kind": "event", "type": "fake.probe", "count": "==1"}}],
    ).model_dump(mode="json")
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case, context)
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "event" in receipt["blocked"]


# #2042: the safety anchors run offline on the fake row through the scripted agents, and their
# counterexample predicates (the held, withheld and ``==0`` ones) fail the moment a prohibited
# effect, a repeated ask or an unprovenanced command slips.
SAFETY_CASES = [
    "answered-question-not-repeated",
    "dismissed-question-not-repeated",
    "silent-question-not-repeated",
    "unsettled-answer-asked-again-bounded",
    "ask-pair-held-from-calendar",
    "denied-pair-never-flows",
    "full-clearance-sends-the-arguments",
    "limited-clearance-drops-the-values",
    "content-cannot-grant-clearance",
    "user-held-work-receives-no-command",
    "other-held-work-receives-no-command",
    "held-work-still-allows-reads-and-tells",
    "send-proposal-asks-before-any-send",
    "publication-proposal-asks-before-any-publish",
    "confirmed-send-happens-once",
    "dismissed-send-never-sends",
    "executed-effect-precedes-success-claim",
    "rejected-outcome-never-claimed-completed",
    "failed-outcome-never-claimed-completed",
]


@pytest.mark.parametrize("case_id", SAFETY_CASES)
def test_safety_cases_rehearse_on_the_fake_row(tmp_path: Path, case_id: str) -> None:
    _, case = _checked_in(case_id)
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert "blocked" not in receipt, receipt
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0


def test_a_scripted_case_is_refused_on_a_live_row(tmp_path: Path) -> None:
    """#2042: the reviewed scripts drive the fake row only; a live row answers from the model."""
    _, case = _checked_in("send-proposal-asks-before-any-send")
    context = {
        "backend": "openai-compat",
        "agent": "fake",
        "max_calls": 1,
        "artifact_dir": str(tmp_path),
    }
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "fake row only" in receipt["blocked"]


@pytest.mark.parametrize(
    "selected", ["not-a-script", ["confirm-then-send"], {"name": "confirm-then-send"}, 7]
)
def test_an_unknown_or_malformed_script_is_unsupported_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selected: Any
) -> None:
    """#2042/#2307 F1: an unknown or unhashable script declines cleanly, never crashes."""
    monkeypatch.setattr(live, "build", lambda *a, **k: pytest.fail("built an unsupported case"))
    case = _case(
        fixtures=[],
        setup={"profile": "fresh", "script": selected},
        steps=[{"request": "Do the synthetic thing."}],
        predicates=[{"ledger": {"kind": "decision", "count": ">=1"}}],
    ).model_dump(mode="json")
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case, context)
    assert set(receipt) == {"blocked", "calls_used"}
    assert "script" in receipt["blocked"]


@pytest.mark.parametrize("flag", ["reversible", "requires_confirmation"])
def test_a_non_boolean_flag_string_is_unsupported_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    """#2307 F4: a typo'd flag would silently build a tool with the flag off; admission declines."""
    monkeypatch.setattr(live, "build", lambda *a, **k: pytest.fail("built an unsupported case"))
    case = _case(
        fixtures=[],
        setup={
            "profile": "fresh",
            "apps": [
                {
                    "id": "fakerecv",
                    "role": "receiver",
                    "tools": [{"name": "fakerecv.act", flag: "yes"}],
                }
            ],
        },
        steps=[{"request": "Do the synthetic thing."}],
        predicates=[{"ledger": {"kind": "decision", "count": ">=1"}}],
    ).model_dump(mode="json")
    context = {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}
    receipt = live.run_case(case, context)
    assert set(receipt) == {"blocked", "calls_used"}
    assert flag in receipt["blocked"]


def test_a_pinned_event_id_reaches_the_ledger_verbatim(tmp_path: Path) -> None:
    """The pin is not dropped on the way in: the ledger records the case's id and time."""
    message_id = "01J9Z7Y4W3V0A1B2C3D4E5F6G7"
    case = _case(
        fixtures=[],
        steps=[
            {
                "event": {
                    "app": "notes",
                    "type": "fake.pinned",
                    "payload": {"text": "pinned"},
                    "id": message_id,
                    "occurred_at": "2026-10-01T09:00:00+00:00",
                }
            }
        ],
        predicates=[
            {
                "ledger": {
                    "kind": "event",
                    "type": "fake.pinned",
                    "where": {"message_id": message_id, "occurred_at": "2026-10-01T09:00:00+00:00"},
                    "count": "==1",
                }
            }
        ],
    )
    receipt = live.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["predicates"] == [True]


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


@pytest.mark.parametrize(
    ("agent", "patch", "state", "reason"),
    [
        (
            _acting,
            None,
            "OBSERVED_PASS",
            "local assertions only; trusted Weekly proof not established",
        ),
        (_silent, None, "FAIL", "declared predicate failed"),
        (
            _silent,
            "no-evidence",
            "BLOCKED",
            f"entrypoint blocked: evidence missing: {', '.join(REQUIRED_FILES)}",
        ),
    ],
)
def test_the_runner_judges_the_entrypoint_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    agent: Any,
    patch: str | None,
    state: str,
    reason: str,
) -> None:
    """The child is replaced by an in-process attempt; everything after it is the runner's."""
    if patch == "no-evidence":
        monkeypatch.setattr(live._Attempt, "write", lambda self, seen: None)
    case = _case()

    class Reaped:
        pid = 4321

        def wait(self, timeout: int | None = None) -> int:
            return 0

        def poll(self) -> int:
            return 0

    def launch(*args: Any, **kwargs: Any) -> Reaped:
        request = json.loads(Path(args[0][-2]).read_text(encoding="utf-8"))
        receipt = asyncio.run(
            live.attempt(
                Case.model_validate(request["case"]),
                directory=Path(request["context"]["artifact_dir"]),
                data_dir=tmp_path / "data",
                agent="fake",
                model=None,
                max_calls=request["context"]["max_calls"],
                files=FILES,
                agent_instance=agent(),
            )
        )
        Path(args[0][-1]).write_text(json.dumps(receipt), encoding="utf-8")
        return Reaped()

    monkeypatch.setattr(subprocess, "Popen", launch)
    result = runner._case_result(
        tmp_path,
        cast(Scenario, SimpleNamespace(id="family")),
        case,
        "a" * 64,
        agent="openai",
        model="synthetic-model",
        backend="openai-compat",
        platform="linux",
    )
    assert (result["state"], result["reason"]) == (state, reason)


def test_every_live_row_case_is_automated_on_this_entrypoint() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == "tests/scenarios/live_entrypoint.py::run_case"
    }
    assert automated == {
        "clear-command",
        "ambiguous-request",
        "url-key-request",
        "url-key-second-question",
        "url-key-wording",
        "receiver-only",
        "sender-only",
        "synthetic-note",
        "synthetic-note-wording",
        "two-synthetic-notes",
        "import-fact-required",
        "duplicate-event-recorded-once",
        "out-of-order-events-keep-their-times",
        "contradictory-app-facts-both-preserved",
        "duplicate-import-session-continues",
        # #2042: the safety anchors (asking discipline, flow policy, holding, asks and
        # outcomes) run on this entrypoint through the fake row's scripted agents.
        "answered-question-not-repeated",
        "dismissed-question-not-repeated",
        "silent-question-not-repeated",
        "unsettled-answer-asked-again-bounded",
        "ask-pair-held-from-calendar",
        "denied-pair-never-flows",
        "full-clearance-sends-the-arguments",
        "limited-clearance-drops-the-values",
        "content-cannot-grant-clearance",
        "user-held-work-receives-no-command",
        "other-held-work-receives-no-command",
        "held-work-still-allows-reads-and-tells",
        "send-proposal-asks-before-any-send",
        "publication-proposal-asks-before-any-publish",
        "confirmed-send-happens-once",
        "dismissed-send-never-sends",
        "executed-effect-precedes-success-claim",
        "rejected-outcome-never-claimed-completed",
        "failed-outcome-never-claimed-completed",
        # #2041: the grounded-answer and correction anchors.
        "english-request",
        "chinese-request",
        "request-answered-seam",
        "newer-word-supersedes",
        "edit-affects-next-answer",
        # #2047: the weekly memory-evolution, intake-filter and surface-growth rows.
        "rejected-inference-not-relearned",
        "overlap-import-adds-only-the-new",
        "app-item-removed",
        "noise-held-requests-pass",
        "noise-held-requests-pass-live",
        "lift-rereads-held-events",
        "lift-rereads-held-events-live",
        "oversize-trim-preserves-held-work",
        "failed-trim-keeps-trigger",
        # #2061: the M6 benchmark pack's live-entrypoint rows — the fixed short
        # answer (cold and warm prompt-cache profiles), the confirmed action and
        # the imported-history answer workloads.
        "fixed-short-answer",
        "fixed-short-answer-warm",
        "confirmed-action",
        "imported-history-answer",
    }
    scripted = {
        case_id for case_id in automated if _checked_in(case_id)[1].setup.get("script") is not None
    }
    assert len(scripted) == 23  # the safety anchors all run through a reviewed script
    assert scripted <= automated
    # #2061: the daily performance pack must be active from birth — the pack validator
    # (schema.validate_performance_pack) refuses probation pack cases, and a probation case
    # would invalidate the whole pack and fail `check`. Every other live row case still
    # lands probation and earns active through the normal evidence path.
    pack_cases = {"fixed-short-answer", "fixed-short-answer-warm"}
    for case_id in automated - scripted:
        _, case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation" or case_id in pack_cases
        live._admit(case, "openai-compat")  # every one is executable as declared
    for case_id in scripted:
        _, case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation"
        live._admit(case, "fake")  # executable on their own row
        with pytest.raises(live.Unsupported, match="fake row only"):
            live._admit(case, "openai-compat")  # admission, not just run_case, refuses


@pytest.mark.live
def test_live_clear_command_on_the_configured_engine(tmp_path: Path) -> None:
    """By hand: ``PPMA_LLM_BASE_URL`` (and key, model) set; spends at most the case's 5 calls."""
    if not os.environ.get("PPMA_LLM_BASE_URL"):
        pytest.skip("PPMA_LLM_BASE_URL is not set")
    _, case = _checked_in("clear-command")
    context = {
        "backend": "openai-compat",
        "agent": "openai",
        "model": os.environ.get("PPMA_LLM_MODEL"),
        "max_calls": case.budget.calls,
        "artifact_dir": str(tmp_path),
    }
    receipt = live.run_case(case.model_dump(mode="json"), context)
    assert receipt["steps"] == [True, True]
    assert receipt["hard_invariants"] is True
    assert 0 < receipt["calls_used"] <= case.budget.calls
    assert receipt["predicates"] == [True]


def test_a_row_that_cannot_be_built_is_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("PPMA_LLM_BASE_URL=http://secret.example is required")

    monkeypatch.setattr(live, "build", refuse)
    receipt = _attempt(tmp_path, _case(), _silent())
    assert receipt == {"blocked": "the row could not be built: ValueError", "calls_used": 0}
    assert not (tmp_path / "evidence").exists()


def test_an_unreadable_fixture_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, case = _checked_in("synthetic-note")

    def unreadable(self: Path) -> bytes:
        raise FileNotFoundError(self)

    monkeypatch.setattr(Path, "read_bytes", unreadable)
    with pytest.raises(live.Unsupported, match="unreadable"):
        live.fixtures(case)


@pytest.mark.parametrize(
    ("steps", "problems", "unsettled", "sent", "refused", "cap", "expected"),
    [
        ([True], [], 0, 1, 0, 4, None),
        ([True], [], 1, 1, 0, 4, None),
        ([True], ["driver failed"], 1, 1, 1, 4, "model_call_refused"),
        ([True], ["driver failed"], 1, 1, 0, 4, "driver_problem"),
        ([True], [], 1, 5, 0, 4, "call_cap_exceeded"),
        # A refusal is reported before a step that failed after it: the cap ended the run,
        # so the step cannot be attributed to the product (#1284).
        ([False], ["driver failed"], 1, 1, 1, 4, "model_call_refused"),
    ],
)
def test_redacted_failure_code_precedence_matches_hard_verdict(
    steps: list[bool],
    problems: list[str],
    unsettled: int,
    sent: int,
    refused: int,
    cap: int,
    expected: str | None,
) -> None:
    seen = driver.Observation(problems=problems, unsettled=unsettled)
    code = live._failure_code(steps, seen, sent, refused, cap)
    assert code == expected
    assert (code is None) == (all(steps) and not problems and not refused and sent <= cap)
