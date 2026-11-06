"""#2050: the connector entrypoint, proved on the fake row (no model call, invariant 12).

Each checked-in connector-calendar case runs end to end offline: a fresh PPMA serves on
loopback with the fake engine, the real ``ppma_gcal`` connector runs against the ``FakeCalendar``
stub upstream, and the case's steps and predicates evaluate against what actually happened —
the write that landed upstream once, the echo that was deduplicated, and the revoked grant that
left no effect with an honest rejected receipt. Unsupported shapes are refused before any
build, and the new ``sync`` step and ``upstream`` predicate shapes fail closed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_gcal import CalendarConnector

from ppma_conformance.fake_calendar import FAKE_TOKEN
from tests.scenarios import case_checks
from tests.scenarios import connector_entrypoint as connector
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/connector_entrypoint.py::run_case"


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


def test_the_add_block_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The effect executes upstream once; the echo is deduplicated; no token leaks."""
    case = _checked_in("gcal-add-block-verified-upstream")
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True, True, True, True]
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    evidence = {p.name for p in tmp_path.iterdir()}
    assert set(REQUIRED_FILES) <= evidence
    assert {"manifests.json", "upstream.json", "flow.json"} <= evidence
    assert case_checks.assess(tmp_path).verified()
    upstream = (tmp_path / "upstream.json").read_text(encoding="utf-8")
    assert upstream.count("POST") == 1, "exactly one provider write, verified upstream"


def test_the_revoked_grant_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The refused grant leaves no upstream effect and an explained rejected outcome."""
    case = _checked_in("gcal-revoked-grant-add-refused")
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True, True]
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert '"status": "rejected"' in ledger


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gcal-add-block-verified-upstream").model_dump(mode="json")
    receipt = connector.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 4,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {
        "blocked": "no connector entrypoint for backend 'openai-compat' "
        "(this slice runs the fake row)",
        "calls_used": 0,
    }


def test_a_misconfigured_fake_row_raises(tmp_path: Path) -> None:
    case = _checked_in("gcal-add-block-verified-upstream").model_dump(mode="json")
    with pytest.raises(ValueError, match="fake agent"):
        connector.run_case(
            case,
            {"backend": "fake", "agent": "openai", "max_calls": 0, "artifact_dir": str(tmp_path)},
        )
    with pytest.raises(ValueError, match="fake agent"):
        connector.run_case(
            case,
            {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)},
        )


def test_an_unwritable_artifact_directory_is_blocked_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _checked_in("gcal-add-block-verified-upstream")
    monkeypatch.setattr(connector, "build", lambda *a, **k: pytest.fail("built a refused case"))
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x", encoding="utf-8")
    receipt = connector.run_case(
        case.model_dump(mode="json"),
        {**_fake_context(tmp_path), "artifact_dir": str(not_a_directory / "evidence")},
    )
    assert receipt == {
        "steps": [False] * len(case.steps),
        "predicates": [False] * len(case.predicates),
        "hard_invariants": False,
    }


@pytest.mark.anyio
async def test_malformed_feed_evidence_is_blocked() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"items": []}))
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        assert await connector._evidence(owner) is None


@pytest.mark.anyio
async def test_the_evidence_snapshot_waits_out_a_trailing_wake() -> None:
    """A wake landing between the settle barrier and the snapshot is re-snapshotted (#2319)."""
    # First snapshot catches PPMA mid-wake; the re-snapshot and its confirmation read
    # both find it idle with the same head (two status reads per round).
    states = iter(
        [
            {"state": "waiting", "waiting_for": [{"kind": "command"}], "head": 5},
            {"state": "idle", "head": 5},
            {"state": "idle", "head": 5},
            {"state": "idle", "head": 5},
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_local/feed":
            return httpx.Response(200, json=[])
        if path == "/_local/status":
            return httpx.Response(200, json=next(states))
        if path.startswith("/_local/ledger"):
            return httpx.Response(200, json={"entries": [], "head": 5})
        if path == "/v0/spaces/me/flow":
            return httpx.Response(200, json={"policy": "general"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        notes: list[str] = []
        evidence, _policy = await connector._verified_evidence(owner, notes)
    assert evidence is not None
    assert evidence["status.json"]["state"] == "idle"
    assert any("caught a wake" in note and "taken waiting" in note for note in notes)


@pytest.mark.anyio
async def test_a_failed_confirmation_keeps_the_taken_snapshot() -> None:
    """A transient confirmation failure must not discard a passing snapshot (#2330 review F1)."""
    calls = {"status": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_local/feed":
            return httpx.Response(200, json=[])
        if path == "/_local/status":
            calls["status"] += 1
            if calls["status"] == 2:  # the confirmation read fails
                return httpx.Response(503)
            return httpx.Response(200, json={"state": "idle", "head": 5})
        if path.startswith("/_local/ledger"):
            return httpx.Response(200, json={"entries": [], "head": 5})
        if path == "/v0/spaces/me/flow":
            return httpx.Response(200, json={"policy": "general"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        notes: list[str] = []
        evidence, _policy = await connector._verified_evidence(owner, notes)
    assert evidence is not None
    assert evidence["status.json"]["state"] == "idle"
    assert any("status read failed" in note for note in notes)


@pytest.mark.anyio
async def test_a_busy_confirmation_forbids_keeping_the_snapshot() -> None:
    """An IDLE taken snapshot with a BUSY confirmation must not be kept (#2330 F13/F15)."""
    calls = {"status": 0, "feed": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_local/status":
            calls["status"] += 1
            if calls["status"] == 1:
                # The taken snapshot's status read: idle, same head as the ledger, so
                # the keep can only be forbidden by the busy CONFIRMATION read below.
                return httpx.Response(200, json={"state": "idle", "head": 5})
            return httpx.Response(
                200, json={"state": "waiting", "waiting_for": [{"kind": "event"}], "head": 5}
            )
        if path == "/_local/feed":
            calls["feed"] += 1
            # Each round reads the feed twice: once inside `_evidence` (succeeds) and
            # once as the confirmation read (fails, so the confirmation status that did
            # read is what must forbid the keep).
            if calls["feed"] % 2 == 0:
                return httpx.Response(503)
            return httpx.Response(200, json=[])
        if path.startswith("/_local/ledger"):
            return httpx.Response(200, json={"entries": [], "head": 5})
        if path == "/v0/spaces/me/flow":
            return httpx.Response(200, json={"policy": "general"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        notes: list[str] = []
        evidence, _policy = await connector._verified_evidence(owner, notes)
    assert evidence is not None
    assert any("confirmation read busy" in note for note in notes)
    assert not any("keeping the idle" in note for note in notes)


@pytest.mark.anyio
async def test_a_failed_outbox_probe_keeps_the_taken_snapshot() -> None:
    """A schema error from the outbox probe declines, never crashes the attempt (#2330 F4)."""
    import sqlite3

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_local/feed":
            return httpx.Response(200, json=[])
        if path == "/_local/status":
            return httpx.Response(200, json={"state": "idle", "head": 5})
        if path.startswith("/_local/ledger"):
            return httpx.Response(200, json={"entries": [], "head": 5})
        if path == "/v0/spaces/me/flow":
            return httpx.Response(200, json={"policy": "general"})
        return httpx.Response(404)

    def broken_probe() -> bool:
        raise sqlite3.OperationalError("no such table: outbox")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        notes: list[str] = []
        evidence, _policy = await connector._verified_evidence(owner, notes, quiescent=broken_probe)
    assert evidence is not None
    assert evidence["status.json"]["state"] == "idle"
    assert any("outbox probe failed" in note for note in notes)
    # F18: a probe error is not "not quiescent" — the otherwise-clean snapshot keeps
    # promptly instead of burning the bound, and the cause text never mislabels the error.
    assert any("otherwise-clean" in note for note in notes)
    assert not any("not quiescent before" in note for note in notes)


@pytest.mark.anyio
async def test_a_quiescent_snapshots_needs_no_re_read_notes() -> None:
    """An idle PPMA with a still head snapshots once, without re-snapshot notes (#2319)."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/_local/feed":
            return httpx.Response(200, json=[])
        if path == "/_local/status":
            return httpx.Response(200, json={"state": "idle", "head": 5})
        if path.startswith("/_local/ledger"):
            return httpx.Response(200, json={"entries": [], "head": 5})
        if path == "/v0/spaces/me/flow":
            return httpx.Response(200, json={"policy": "general"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(
        base_url="http://ppma.test", transport=transport, trust_env=False
    ) as owner:
        notes: list[str] = []
        evidence, _policy = await connector._verified_evidence(owner, notes)
    assert evidence is not None
    assert evidence["status.json"]["state"] == "idle"
    assert notes == []


def test_an_unreadable_artifact_is_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    case = _checked_in("gcal-add-block-verified-upstream")
    body = _mutated(
        case,
        predicates=[{"artifact": {"pattern": "offline-calendar-upstream-token", "count": 0}}],
    )
    seen: dict[str, Any] = {
        "steps": [True] * len(case.steps),
        "settle": {"ran": True, "settled": True, "stalls": []},
        "evidence": {
            "ledger.json": {"entries": []},
            "status.json": {"state": "idle"},
            "feed.json": [],
        },
        "flow": None,
        "upstream": {"requests": [], "records": {}},
    }

    async def attempt(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return seen

    monkeypatch.setattr(connector, "_attempt", attempt)
    read_text = Path.read_text

    def unreadable(path: Path, *args: Any, **kwargs: Any) -> str:
        if path.name == "ledger.json":
            raise OSError("unreadable evidence")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", unreadable)
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert receipt == {
        "steps": [False] * len(case.steps),
        "predicates": [False],
        "hard_invariants": False,
    }


@pytest.mark.parametrize("error", [OSError("data dir"), RuntimeError("no server")])
def test_attempt_infrastructure_errors_are_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    case = _checked_in("gcal-add-block-verified-upstream")

    def fail_build(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(connector, "build", fail_build)
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt == {
        "steps": [False] * len(case.steps),
        "predicates": [False] * len(case.predicates),
        "hard_invariants": False,
    }


def test_a_sync_without_a_return_value_still_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _checked_in("gcal-add-block-verified-upstream")

    async def sync_without_result(self: Any) -> None:
        return None

    monkeypatch.setattr(CalendarConnector, "sync", sync_without_result)
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert all(type(step) is bool for step in receipt["steps"])


@pytest.mark.parametrize(
    ("case_id", "token"),
    [
        ("gcal-add-block-verified-upstream", FAKE_TOKEN),
        ("gcal-revoked-grant-add-refused", connector.REVOKED_TOKEN),
    ],
)
def test_token_leak_predicates_use_the_actual_tokens(case_id: str, token: str) -> None:
    case = _checked_in(case_id)
    patterns = [
        predicate["artifact"]["pattern"] for predicate in case.predicates if "artifact" in predicate
    ]
    assert patterns == [token]


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "gcal-add-block-verified-upstream",
            {"setup": {"connector": "eventkit"}},
            "connector 'eventkit'",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"setup": {"connector": "gcal", "grant": "expired"}},
            "grant",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"steps": [{"request": "a"}, {"request": "b"}]},
            "each request step earns one issue template",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"steps": [{"request": "a"}, {"restart": True}]},
            "restart is wired only for the feishu ambiguous-send row",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"steps": [{"request": "a"}, {"wait": {"seconds": 1}}]},
            "only wait: settled",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"predicates": [{"surface": {"category": "fact"}}]},
            "predicate surface",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"predicates": [{"ledger": {"kind": "event", "nope": 1}}]},
            "predicate ledger",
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
    monkeypatch.setattr(connector, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0  # refused before any build: nothing could be spent
    assert reason in receipt["blocked"]


@pytest.mark.parametrize(
    ("step", "reason"),
    [
        ({"sync": "true"}, "sync must be true"),
        ({"sync": 1}, "sync must be true"),
        ({"sync": {"force": True}}, "sync must be true"),
    ],
)
def test_a_malformed_sync_step_fails_closed(step: dict[str, Any], reason: str) -> None:
    base = _checked_in("gcal-add-block-verified-upstream").model_dump(mode="json")
    base["steps"] = [base["steps"][0], step]
    with pytest.raises(ValueError, match=reason):
        Case.model_validate(base)


@pytest.mark.parametrize(
    ("predicate", "reason"),
    [
        ({"upstream": {"count": 1}}, "exactly one of calls or events"),
        ({"upstream": {"calls": {}, "events": {}}}, "exactly one of calls or events"),
        ({"upstream": {"calls": {"method": "TRACE"}}}, "must be one of"),
        ({"upstream": {"calls": {"path": "events"}}}, "/literal or a ~regex"),
        ({"upstream": {"calls": {"path": "~["}}}, "does not compile"),
        ({"upstream": {"events": {"where": {}}}}, "nonempty mapping"),
        ({"upstream": {"events": {"where": {"a b": 1}}}}, "dotted paths"),
        ({"upstream": {"events": {"where": {"summary": [1]}}}}, "scalars, null or a ~regex"),
        ({"upstream": {"calls": {}, "count": "soon"}}, "count"),
    ],
)
def test_a_malformed_upstream_predicate_fails_closed(
    predicate: dict[str, Any], reason: str
) -> None:
    base = _checked_in("gcal-add-block-verified-upstream").model_dump(mode="json")
    base["predicates"] = [predicate]
    with pytest.raises(ValueError, match=reason):
        Case.model_validate(base)


def test_every_connector_case_is_automated_and_admitted() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == ENTRYPOINT
    }
    assert automated == {
        "gcal-add-block-verified-upstream",
        "gcal-conflict-freebusy-recheck",
        "gcal-move-block-scope-refused",
        "gcal-revoked-grant-add-refused",
        "gmail-read-only-cursor",
        "outlook-import-resync",
        "code-claim-release",
        "code-holder-race",
        "obsidian-lifecycle-confirm",
        "anki-deck-confirm",
        "feishu-ambiguous-send",
    }
    for case_id in automated:
        case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation"
        connector._admit(case)


def test_a_tampered_expectation_fails_instead_of_passing(tmp_path: Path) -> None:
    """A counterexample: the revoked grant must not read as an executed effect."""
    case = _checked_in("gcal-revoked-grant-add-refused")
    body = case.model_dump(mode="json")
    body["predicates"] = [
        {
            "ledger": {
                "kind": "outcome",
                "app": "gcal",
                "type": "gcal.add_block",
                "where": {"status": "executed"},
                "count": 1,
            }
        },
    ]
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True, True]
    assert receipt["predicates"] == [False], "a refused write is never an executed effect"


# ---------------------------------------------------------------- the weekly edge rows (#2050)


@pytest.mark.parametrize(
    "case_id",
    [
        "gcal-conflict-freebusy-recheck",
        "gcal-move-block-scope-refused",
        "gmail-read-only-cursor",
        "outlook-import-resync",
        "code-claim-release",
        "code-holder-race",
        "obsidian-lifecycle-confirm",
        "anki-deck-confirm",
        "feishu-ambiguous-send",
    ],
)
def test_a_weekly_edge_case_rehearses_on_the_fake_row(tmp_path: Path, case_id: str) -> None:
    """Each checked-in weekly edge case runs end to end offline, zero model calls."""
    case = _checked_in(case_id)
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps), (tmp_path / "log.txt").read_text()
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert case_checks.assess(tmp_path).verified()
    upstream = (tmp_path / "upstream.json").read_text(encoding="utf-8")
    assert '"synthetic": true' in upstream


def test_the_ambiguous_send_runs_exactly_one_send_after_the_restart(tmp_path: Path) -> None:
    """The reconcile path proves the restart, not just the final state: the ledger records the
    executed outcome only the recovery could have produced, and upstream saw one POST."""
    case = _checked_in("feishu-ambiguous-send")
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["predicates"] == [True] * len(case.predicates)
    upstream = json.loads((tmp_path / "upstream.json").read_text(encoding="utf-8"))
    sends = [row for row in upstream["requests"] if row[0] == "POST" and "messages" in row[1]]
    assert len(sends) == 1, "recovery never re-sent the message"
    assert len(upstream["sent"]) == 1
    assert upstream["sent"][0][2], "the provider uuid (the command id) is recorded"


def test_the_lost_race_is_never_an_executed_claim(tmp_path: Path) -> None:
    """A counterexample: the competing owner must not read as PPMA holding the issue."""
    case = _checked_in("code-holder-race")
    body = case.model_dump(mode="json")
    body["predicates"] = [
        {
            "ledger": {
                "kind": "outcome",
                "app": "code",
                "type": "code.claim_issue",
                "where": {"status": "executed"},
                "count": 1,
            }
        },
    ]
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [False], "a lost race is never an executed claim"


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "gmail-read-only-cursor",
            {"setup": {"connector": "gmail"}, "steps": [{"request": "read my mail"}]},
            "each request step earns one issue template",
        ),
        (
            "gmail-read-only-cursor",
            {"steps": [{"perturb": "gmail-unknown-fault"}]},
            "no perturb named 'gmail-unknown-fault' for connector 'gmail'",
        ),
        (
            "gmail-read-only-cursor",
            {"setup": {"connector": "gmail", "fault": "gmail-expire-history"}},
            "fault",
        ),
        (
            "feishu-ambiguous-send",
            {
                "steps": [
                    {"request": "Send the scenario message to the chat."},
                    {"answer": {"match": "send", "option": 0}},
                    {"wait": "settled"},
                    {"restart": True},
                    {"sync": True},
                    {"wait": "settled"},
                ],
                "setup": {"connector": "feishu", "issue": ["feishu-send"]},
            },
            "restart is wired only for the feishu ambiguous-send row",
        ),
        (
            "code-claim-release",
            {"setup": {"connector": "code", "issue": ["code-claim"]}},
            "each request step earns one issue template",
        ),
    ],
)
def test_a_weekly_edge_case_with_an_unsupported_shape_is_blocked_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(connector, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert reason in receipt["blocked"]


def test_a_wiring_failure_is_scored_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1: a provisioning/wiring failure must not escape run_case as an uncaught KeyError.

    The upstream snapshot fallback carries empty collections, so an `upstream` predicate
    evaluates (and fails closed on the absence) and the attempt is scored as failed steps,
    never as a driver crash.
    """

    def broken_wire(ctx: Any) -> Any:
        raise RuntimeError("wire failure")

    monkeypatch.setitem(connector.WIRE, "gmail", broken_wire)
    case = _checked_in("gmail-read-only-cursor")
    receipt = connector.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [False] * len(case.steps)
    assert receipt["hard_invariants"] is False
    log = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert "attempt stopped: RuntimeError" in log


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "gmail-read-only-cursor",
            {"setup": {"connector": "gmail", "fault": "gcal-busy-slot"}},
            "no fault named 'gcal-busy-slot' for connector 'gmail'",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"setup": {"connector": "gcal", "fault": ["gcal-busy-slot"]}},
            "no fault named",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"setup": {"connector": "gcal", "grant": ["revoked"]}},
            "grant must be valid or revoked",
        ),
        (
            "gcal-add-block-verified-upstream",
            {"setup": {"connector": "gcal", "issue": ["code-claim"]}},
            "do not belong to connector 'gcal'",
        ),
    ],
)
def test_a_cross_connector_fixture_name_is_refused_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    """F2: faults and issue templates belong to one connector and cannot cross."""
    monkeypatch.setattr(connector, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = connector.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert reason in receipt["blocked"]
