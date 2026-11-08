"""#2048: the runtime recovery entrypoint, proved on the fake row (no model call, invariant 12).

Each checked-in weekly recovery case runs end to end offline: a fresh PPMA on the configured
engine seam over real SQLite, the EngineManager switch through the real
``PUT /_local/engines/main`` route, graceful restarts and a SIGKILL mid-ingest — and the case's
predicates evaluate against what actually happened: the 429 burst absorbed inside one bounded
retry level with the engine still connected, the accepted event recorded and decided exactly
once across a crash, and the outage event parked pending until the saved engine's restore
decided it without a restart or a duplicate effect. Unsupported shapes are refused before any
build, never half run.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.api import helpers as api_helpers
from tests.scenarios import runtime_entrypoint as runtime
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir
from tests.soak import driver

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/runtime_entrypoint.py::run_case"


def _case(case_id: str) -> tuple[Scenario, Case]:
    for scenario, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return scenario, case
    raise AssertionError(case_id)


def _checked_in(case_id: str) -> Case:
    return _case(case_id)[1]


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


def test_the_crash_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """SIGKILL mid-ingest loses nothing: the accepted event is recorded and decided once."""
    case = _checked_in("crash-mid-ingest-loses-nothing")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 5
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}
    # The crashed generation accepted the event before it died: the merged ledger must
    # still show it exactly once, not zero (lost) and not two (re-accepted on restart).
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert ledger.count('"type": "fake.note"') == 1


def test_the_gateway_429_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The burst burns inside one bounded retry level; the engine ends connected."""
    case = _checked_in("gateway-429-retries-connected")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 4
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    status = (tmp_path / "status.json").read_text(encoding="utf-8")
    assert '"permanent": 0' in status
    assert '"not_cleared": 0' in status


def test_the_restart_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """#2044: a graceful stop/start keeps every accepted effect and asks nothing new."""
    case = _checked_in("graceful-restart-keeps-state-quiet")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 8
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    # The pinned per-task counts prove the restart spent no startup inference.
    assert status["engine_faults"]["scripted_calls"]["ingest.extract"] == 2
    feed = json.loads((tmp_path / "feed.json").read_text(encoding="utf-8"))
    assert any("before the restart" in str(item.get("body")) for item in feed)


def test_the_clean_crash_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """#2044: a kill right after the accept still lands the event exactly once."""
    case = _checked_in("crash-restart-loses-nothing")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 5
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert ledger.count('"type": "fake.note"') == 1


def test_a_killed_generation_leaves_no_async_errors_for_later_tests(tmp_path: Path) -> None:
    case = _checked_in("crash-mid-ingest-loses-nothing")
    with driver.capture_errors() as errors:
        receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
        gc.collect()
        gc.collect()
    assert receipt["hard_invariants"] is True
    assert errors.lines == []


def test_the_outage_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """A dead engine parks the event; the saved engine's restore decides it without a restart."""
    case = _checked_in("outage-pending-then-restored")
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 8
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


@pytest.mark.parametrize(
    "case_id",
    [
        "timeout-retries-bounded-then-connected",
        "malformed-answer-fails-permanent-no-retry",
        "crash-mid-decide-loses-nothing",
        "outcome-settles-command-after-restart",
        "duplicate-outcome-settles-once",
        "rejected-outcome-never-claims-completed",
        "burst-does-not-starve-direct-requests",
        "money-liability-kept-across-switch-and-restart",
        "replay-fails-closed-on-changed-context",
        "switch-mid-run-remembers-settings-key-and-trust",
        "switch-mid-run-keeps-answering",
        "offline-stub-agree-on-the-answer",
        # #2055 biweekly endurance rows run the same entrypoint on the fake row.
        "mixed-session-compressed",
        "large-history-burst-compressed",
        "repeated-outage-shutdown",
    ],
)
def test_a_new_weekly_case_runs_end_to_end_on_the_fake_row(tmp_path: Path, case_id: str) -> None:
    """#2315 F12: admission alone does not run a case — each new weekly row must.

    The receipt asserts every step and predicate, the hard invariants, and the evidence
    files, exactly as the three original cases' tests do.
    """
    case = _checked_in(case_id)
    receipt = runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
    receipt = runtime.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 1,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {
        "blocked": "the runtime entrypoint runs the fake row alone",
        "calls_used": 0,
    }


def test_a_nonzero_call_ceiling_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
    receipt = runtime.run_case(
        case,
        {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)},
    )
    assert receipt == {"blocked": "the offline row spends no calls", "calls_used": 0}


def test_a_missing_artifact_directory_raises(tmp_path: Path) -> None:
    case = _checked_in("gateway-429-retries-connected").model_dump(mode="json")
    with pytest.raises(ValueError, match="artifact directory"):
        runtime.run_case(case, {"backend": "fake", "agent": "fake", "max_calls": 0})


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "fresh", "import": "me.zip"}},
            "setup keys",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "seeded"}},
            "only a fresh profile",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "fresh", "engine": "openai"}},
            "setup engine",
        ),
        (
            "gateway-429-retries-connected",
            {"setup": {"profile": "fresh", "engine_faults": {"boom": 1}}},
            "engine_faults keys",
        ),
        (
            "gateway-429-retries-connected",
            {"setup": {"profile": "fresh", "engine_faults": {"transient": "two"}}},
            "non-negative integer",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"setup": {"profile": "fresh", "engine_faults": {"hang_on": 7}}},
            "task name",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {
                        "event": {
                            "app": "notes",
                            "type": "fake.note",
                            "payload": {},
                            "bogus": True,
                        }
                    },
                ]
            },
            "event keys",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"steps": [{"engine": {"set": "fake"}}, {"request": "  "}]},
            "nonempty string",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"answer": {"match": "Which", "option": 0}},
                ]
            },
            "step answer",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"parallel": [{"request": "one"}, {"request": "two"}]},
                ]
            },
            "step parallel",
        ),
        (
            "gateway-429-retries-connected",
            {"steps": [{"engine": {"set": "openai"}}]},
            "not an offline-row move",
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"predicates": [{"surface": {"category": "fact"}}]},
            "predicate surface",
        ),
        (
            "outcome-settles-command-after-restart",
            {"setup": {"profile": "fresh"}},
            "outcome step needs setup.command",
        ),
        (
            "outcome-settles-command-after-restart",
            {"steps": [{"outcome": {"status": "bogus"}}]},
            "not a command outcome",
        ),
        (
            "burst-does-not-starve-direct-requests",
            {"steps": [{"burst": {"count": 1}}]},
            "between 2",
        ),
        (
            "switch-mid-run-remembers-settings-key-and-trust",
            {"steps": [{"engine": {"set": "restore", "model": "runtime-a"}}]},
            "restore takes no model",
        ),
        (
            "money-liability-kept-across-switch-and-restart",
            {"setup": {"profile": "fresh", "money": {"daily": "0.01"}}},
            "money must be {daily, attempt}",
        ),
        (
            "replay-fails-closed-on-changed-context",
            {
                "setup": {"profile": "fresh"},
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"event": {"app": "notes", "type": "fake.note", "payload": {}}},
                    {"restart": {"signal": "term", "replay": True}},
                ],
            },
            "replay restart needs setup.record",
        ),
    ],
)
def test_an_unsupported_case_is_blocked_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0  # refused before any build: nothing could be spent
    assert reason in receipt["blocked"]


@pytest.mark.parametrize(
    ("case_id", "change"),
    [
        ("crash-mid-ingest-loses-nothing", {"fixtures": [{"import": "me.zip"}]}),
        ("crash-mid-ingest-loses-nothing", {"steps": []}),
        ("gateway-429-retries-connected", {"steps": [{"restart": "now"}]}),
        (
            "outage-pending-then-restored",
            {"steps": [{"engine": {"set": "fake"}}, {"wait": {"for": "ever"}}]},
        ),
        (
            "crash-mid-ingest-loses-nothing",
            {"predicates": [{"status": {"path": "state", "value": "idle", "extra": True}}]},
        ),
    ],
)
def test_a_malformed_case_fails_closed_at_schema_validation(
    case_id: str, change: dict[str, Any]
) -> None:
    body = _mutated(_checked_in(case_id), **change)
    with pytest.raises(ValueError, match="validation error for Case"):
        Case.model_validate(body)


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
    """#2048 reuses the pinned-event shape: a malformed pin blocks before any build."""
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built an invalid case"))
    event = {"app": "notes", "type": "fake.probe", "payload": {"text": "x"}, **pin}
    body = _mutated(
        _checked_in("crash-mid-ingest-loses-nothing"),
        steps=[{"engine": {"set": "fake"}}, {"event": event}],
        predicates=[{"ledger": {"kind": "event", "type": "fake.probe", "count": "==1"}}],
    )
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert "event" in receipt["blocked"]


def test_every_runtime_case_is_automated_and_admitted() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == ENTRYPOINT
    }
    assert automated == {
        "burst-does-not-starve-direct-requests",
        "crash-mid-decide-loses-nothing",
        "crash-mid-ingest-loses-nothing",
        "crash-restart-loses-nothing",
        "duplicate-outcome-settles-once",
        "gateway-429-retries-connected",
        "graceful-restart-keeps-state-quiet",
        "large-history-burst-compressed",
        "malformed-answer-fails-permanent-no-retry",
        "mixed-session-compressed",
        "money-liability-kept-across-switch-and-restart",
        "offline-stub-agree-on-the-answer",
        "outage-pending-then-restored",
        "outcome-settles-command-after-restart",
        "rejected-outcome-never-claims-completed",
        "repeated-outage-shutdown",
        "replay-fails-closed-on-changed-context",
        "switch-mid-run-keeps-answering",
        "switch-mid-run-remembers-settings-key-and-trust",
        "timeout-retries-bounded-then-connected",
    }
    for case_id in automated:
        case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation"
        # Pin each case's tier: #2048's recovery edges are weekly, #2044's restart
        # anchors are nightly — a shared membership assertion could not catch a case
        # silently moving between tiers (review F12).
        expected_tier = {
            "burst-does-not-starve-direct-requests": "weekly",
            "crash-mid-decide-loses-nothing": "weekly",
            "crash-mid-ingest-loses-nothing": "weekly",
            "crash-restart-loses-nothing": "nightly",
            "duplicate-outcome-settles-once": "weekly",
            "gateway-429-retries-connected": "weekly",
            "graceful-restart-keeps-state-quiet": "nightly",
            "large-history-burst-compressed": "biweekly",
            "malformed-answer-fails-permanent-no-retry": "weekly",
            "mixed-session-compressed": "biweekly",
            "money-liability-kept-across-switch-and-restart": "weekly",
            "offline-stub-agree-on-the-answer": "weekly",
            "outage-pending-then-restored": "weekly",
            "outcome-settles-command-after-restart": "weekly",
            "rejected-outcome-never-claims-completed": "weekly",
            "repeated-outage-shutdown": "biweekly",
            "replay-fails-closed-on-changed-context": "weekly",
            "switch-mid-run-keeps-answering": "weekly",
            "switch-mid-run-remembers-settings-key-and-trust": "weekly",
            "timeout-retries-bounded-then-connected": "weekly",
        }
        assert case.tier == expected_tier[case_id]
        assert case.backends == ["fake"]
        runtime._admit(case)


def test_a_tampered_expectation_fails_instead_of_passing(tmp_path: Path) -> None:
    """A counterexample: the crash must not read as losing the accepted event."""
    case = _checked_in("crash-mid-ingest-loses-nothing")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"ledger": {"kind": "memory", "count": "==0"}}]
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True] * 5
    assert receipt["predicates"] == [False], "a crash mid-ingest loses no accepted work"


@pytest.mark.parametrize(
    "case_id",
    [
        "crash-mid-ingest-loses-nothing",
        "duplicate-outcome-settles-once",
        "gateway-429-retries-connected",
        "malformed-answer-fails-permanent-no-retry",
        "money-liability-kept-across-switch-and-restart",
        "offline-stub-agree-on-the-answer",
        "outage-pending-then-restored",
        "outcome-settles-command-after-restart",
        "rejected-outcome-never-claims-completed",
        "replay-fails-closed-on-changed-context",
        "switch-mid-run-keeps-answering",
        "switch-mid-run-remembers-settings-key-and-trust",
        "timeout-retries-bounded-then-connected",
        # #2055 biweekly endurance rows with pinned event ids.
        "mixed-session-compressed",
        "repeated-outage-shutdown",
    ],
)
def test_every_event_has_an_exact_linked_decision_predicate(case_id: str) -> None:
    case = _checked_in(case_id)
    event_ids = {
        step["event"]["id"]
        for step in case.steps
        if "event" in step and isinstance(step["event"], dict)
    }
    decisions = [
        predicate["ledger"]
        for predicate in case.predicates
        if "ledger" in predicate and predicate["ledger"].get("kind") == "decision"
    ]
    assert len(decisions) == len(event_ids)
    assert {item["where"]["trigger.ref"] for item in decisions} == event_ids
    assert all(item["count"] == "==1" for item in decisions)


def test_the_gateway_restart_drains_an_accepted_event() -> None:
    steps = _checked_in("gateway-429-retries-connected").steps
    assert "event" in steps[1]
    assert steps[2] == {"restart": {"signal": "term"}}


def test_error_records_reach_the_attempt_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_play = runtime._Attempt.play

    def play_with_error(attempt: runtime._Attempt) -> None:
        logging.getLogger("tests.runtime").error("synthetic recovery error")
        original_play(attempt)

    monkeypatch.setattr(runtime._Attempt, "play", play_with_error)
    case = _checked_in("crash-mid-ingest-loses-nothing")
    runtime.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert "error: tests.runtime ERROR: synthetic recovery error" in (
        tmp_path / "log.txt"
    ).read_text(encoding="utf-8")


def _finalization_attempt(tmp_path: Path) -> runtime._Attempt:
    case = _checked_in("crash-mid-ingest-loses-nothing")
    box = runtime._EngineBox(runtime._ScriptedEngine(0, None))
    attempt = runtime._Attempt(
        case, tmp_path, tmp_path / "data", tmp_path / "cfg", box, 0.01, runtime._Plan()
    )
    generation = SimpleNamespace(
        night=SimpleNamespace(seen=SimpleNamespace(problems=[], stalls=[], unsettled=0))
    )

    async def stopped() -> None:
        return None

    generation.graceful_stop = stopped
    attempt.generation = cast(Any, generation)
    attempt.loops = [asyncio.new_event_loop()]
    return attempt


def test_kill_drain_includes_tasks_spawned_by_cancellation() -> None:
    loop = asyncio.new_event_loop()
    children: list[asyncio.Task[None]] = []

    async def parent() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            children.append(asyncio.create_task(asyncio.sleep(60)))
            raise

    task = loop.create_task(parent())
    loop.run_until_complete(asyncio.sleep(0))
    assert runtime._drain_killed_loop(loop, 1) is True
    assert task.cancelled()
    assert [child.cancelled() for child in children] == [True]
    assert not asyncio.all_tasks(loop)
    loop.close()


def test_kill_drain_is_bounded_when_a_task_refuses_cancellation() -> None:
    loop = asyncio.new_event_loop()
    release = asyncio.Event()

    async def stubborn() -> None:
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    task = loop.create_task(stubborn())
    loop.run_until_complete(asyncio.sleep(0))
    started = time.monotonic()
    assert runtime._drain_killed_loop(loop, 0.01) is False
    assert time.monotonic() - started < 1
    release.set()
    loop.run_until_complete(asyncio.wait((task,), timeout=1))
    loop.close()


def test_kill_drain_retrieves_cancellation_exceptions() -> None:
    loop = asyncio.new_event_loop()

    async def fails() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ValueError("cancel cleanup failed") from None

    task = loop.create_task(fails())
    loop.run_until_complete(asyncio.sleep(0))
    problems: list[str] = []
    with driver.capture_errors() as errors:
        assert runtime._drain_killed_loop(loop, 1, problems) is True
        assert isinstance(task.exception(), ValueError)
        del task
        gc.collect()
    assert problems == ["kill cleanup task failed: ValueError: cancel cleanup failed"]
    assert errors.lines == []
    loop.close()


def test_kill_ledger_snapshots_do_not_resume_the_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)
    calls = 0

    def snapshot(space: str, *, after: int, limit: int) -> tuple[int, list[dict[str, Any]]]:
        nonlocal calls
        calls += 1
        return (0, [])

    tap = SimpleNamespace(snapshot=snapshot)
    cast(Any, attempt.generation).app = SimpleNamespace(
        state=SimpleNamespace(local=SimpleNamespace(tap=tap))
    )

    async def forbidden(_: runtime._Attempt) -> list[dict[str, Any]]:
        pytest.fail("a killed generation resumed its ASGI app for ledger evidence")

    monkeypatch.setattr(runtime._Attempt, "_ledger", forbidden)
    attempt._retire_generation(True)
    assert calls == 2
    assert attempt.problems == []


def test_killed_loop_keeps_its_exception_handler_after_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)

    def no_entries(_: runtime._Attempt) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(runtime._Attempt, "_tap_ledger", no_entries)
    attempt._retire_generation(True)
    assert attempt.loops[0].get_exception_handler() is runtime._ignore_killed_loop_error


def test_kill_cleanup_cannot_silently_change_the_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)
    before = [{"kind": "event", "id": "before", "cursor": 1, "at": "one"}]
    after = [*before, {"kind": "event", "id": "after", "cursor": 2, "at": "two"}]
    snapshots = iter((before, after))

    def changed(_: runtime._Attempt) -> list[dict[str, Any]]:
        return next(snapshots)

    monkeypatch.setattr(runtime._Attempt, "_tap_ledger", changed)
    attempt._retire_generation(True)
    assert "kill cleanup changed the crashed generation's ledger" in attempt.problems
    assert attempt.ledger_seen == after


def test_final_settle_is_bounded_and_returns_a_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)

    async def hang(_: runtime._Attempt) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(runtime._Attempt, "_implicit_settle", hang)
    receipt = attempt.finish()
    assert receipt == {"blocked": "final settle or evidence read timed out", "calls_used": 0}
    assert attempt.loops[0].is_closed()
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def test_a_final_evidence_error_returns_blocked_with_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)

    async def fail(_: runtime._Attempt) -> None:
        raise ValueError("damaged final server")

    monkeypatch.setattr(runtime._Attempt, "_implicit_settle", fail)
    receipt = attempt.finish()
    assert receipt == {
        "blocked": "final settle or evidence read failed: ValueError",
        "calls_used": 0,
    }
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}


def test_ledger_snapshots_preserve_genuine_duplicate_rows(tmp_path: Path) -> None:
    attempt = _finalization_attempt(tmp_path)
    rows = [
        {"kind": "decision", "decision_id": "d1", "cursor": 1, "at": "one"},
        {"kind": "decision", "decision_id": "d1", "cursor": 2, "at": "two"},
    ]
    attempt._merge_ledger(rows)
    attempt._merge_ledger(rows)
    assert len(attempt.ledger_seen) == 2
    attempt.generation = cast(Any, SimpleNamespace())
    attempt.loops.append(asyncio.new_event_loop())
    attempt._merge_ledger(rows[:1])
    assert len(attempt.ledger_seen) == 3
    attempt.loops[-1].close()


def test_graceful_restart_shutdown_is_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)

    async def no_entries() -> list[dict[str, Any]]:
        return []

    async def hang() -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(attempt, "_ledger", no_entries)
    cast(Any, attempt.generation).graceful_stop = hang
    with pytest.raises(TimeoutError):
        attempt._retire_generation(False)
    attempt.loops[0].close()


def test_a_failed_ledger_read_is_not_empty_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = _finalization_attempt(tmp_path)
    cast(Any, attempt.generation).app = object()

    async def unavailable(*args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(status=503, body=b"unavailable")

    monkeypatch.setattr(api_helpers, "request", unavailable)
    loop = attempt.loops[0]
    with pytest.raises(runtime._EvidenceReadError, match="503"):
        loop.run_until_complete(attempt._ledger())
    predicate = {"ledger": {"kind": "event", "type": "fake.note", "count": "==0"}}
    assert loop.run_until_complete(attempt._until(predicate, 0.01)) is False
    loop.close()


@pytest.mark.parametrize(
    ("status", "body"),
    [(503, b"unavailable"), (200, b'{"not":"a list"}'), (200, b"not json")],
)
def test_a_failed_feed_read_is_not_empty_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int, body: bytes
) -> None:
    attempt = _finalization_attempt(tmp_path)
    cast(Any, attempt.generation).app = object()

    async def route(app: Any, method: str, path: str, **kwargs: Any) -> Any:
        if path.startswith("/_local/ledger"):
            return SimpleNamespace(status=200, body=b'{"entries":[]}')
        return SimpleNamespace(status=status, body=body)

    monkeypatch.setattr(api_helpers, "request", route)
    with pytest.raises(runtime._EvidenceReadError):
        attempt.loops[0].run_until_complete(attempt._read_evidence())
    attempt.loops[0].close()


def test_a_bounded_status_predicate_needs_a_number() -> None:
    case = _checked_in("burst-does-not-starve-direct-requests")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"status": {"path": "burst.accepted", "op": "<=", "value": "many"}}]
    with pytest.raises(ValueError, match="numeric value"):
        Case.model_validate(body)


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "duplicate-outcome-settles-once",
            {"steps": [{"outcome": {"status": ["executed"]}}]},
            "not a command outcome",
        ),
        (
            "malformed-answer-fails-permanent-no-retry",
            {"setup": {"profile": "fresh", "engine_faults": {"malformed_on": ["ingest.gate"]}}},
            "malformed_on",
        ),
        (
            "money-liability-kept-across-switch-and-restart",
            {"setup": {"profile": "fresh", "dispatch": "yes"}},
            "dispatch must be true",
        ),
        (
            "replay-fails-closed-on-changed-context",
            {"setup": {"profile": "fresh", "record": 1}},
            "record must be true",
        ),
        (
            "outcome-settles-command-after-restart",
            {
                "setup": {
                    "profile": "fresh",
                    "engine_faults": {"malformed_on": "command.decide"},
                    "apps": [{"id": "notes", "tools": [{"name": "notes.add_block"}]}],
                    "command": {"tool": "notes.add_block"},
                }
            },
            "excludes command/dispatch scripts",
        ),
        (
            "duplicate-outcome-settles-once",
            {"steps": [{"outcome": {"status": "executed", "id": "not-a-ulid"}}]},
            "event id must be a ULID",
        ),
        (
            "burst-does-not-starve-direct-requests",
            {"steps": [{"burst": {"count": 24, "request": 7}}]},
            "burst request must be a nonempty string",
        ),
    ],
)
def test_a_refused_shape_blocks_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    """Unhashable or mistyped YAML values refuse before any build, never a TypeError (#2315)."""
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = runtime.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert reason in receipt["blocked"]


def test_a_status_op_must_be_a_string() -> None:
    case = _checked_in("burst-does-not-starve-direct-requests")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"status": {"path": "burst.accepted", "op": ["<="], "value": 3}}]
    with pytest.raises(ValueError, match="status op must be"):
        Case.model_validate(body)
    with pytest.raises(runtime.Unsupported, match="status op"):
        runtime._admit_status_predicate({"path": "burst.accepted", "op": ["<="], "value": 3})


def test_a_missions_predicate_may_not_carry_op() -> None:
    case = _checked_in("money-liability-kept-across-switch-and-restart")
    body = case.model_dump(mode="json")
    body["predicates"] = [{"missions": {"path": "x", "value": 1, "op": "<="}}]
    with pytest.raises(ValueError, match="invalid missions predicate"):
        Case.model_validate(body)


def test_the_money_case_declares_both_ceilings() -> None:
    case = _checked_in("money-liability-kept-across-switch-and-restart")
    plan = runtime._admit(case)
    assert plan.money == ("0.000005", "0.000001")
    assert plan.dispatch is True
    assert plan.transient_on == {"mission.run": 2}


def test_the_switching_case_admits_per_backend_payloads() -> None:
    case = _checked_in("switch-mid-run-remembers-settings-key-and-trust")
    plan = runtime._admit(case)
    assert plan.money is None
