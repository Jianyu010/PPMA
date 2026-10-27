"""A whole soak night on the fake agent (#330; no real model call, invariant 12).

The driver, the stand-in apps, the checks and the metrics together: a night where the Commander
issues a command passes and counts it; a night whose Commander always fails is reported as failed
triggers; the history files and the meal photo reach the model questions as attachments. The
night runs on the default path (SQLite in a temporary data directory), as users run PPMA.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from ppma.core.records import INBOX_APP
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskRequest, PermanentInferenceError
from tests.api import system_helpers as v0
from tests.soak import apps, driver, scenario
from tests.soak.__main__ import (
    _drain_seconds,
    _parser,
    _phase_seconds,
    _stall_seconds,
    main,
)
from tests.soak.checks import run_checks
from tests.soak.metrics import measure

FAST = {"stall_seconds": 5.0, "phase_timeout": 60.0, "drain_timeout": 30.0}


def _notify_diet(request: AskRequest) -> dict[str, Any]:
    return v0.decide([v0.notify_in_view(request, target="diet")])


async def _night(tmp_path: Path, agent: FakeAgent) -> driver.Observation:
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=agent,
        inference="record",
        cassette=tmp_path / "night.cassette.json",
    )
    async with app.router.lifespan_context(app):
        return await driver.play(app, **FAST)


@pytest.mark.anyio
async def test_a_night_with_a_command_passes_and_is_measured(tmp_path: Path) -> None:
    agent = FakeAgent({"command.decide": [_notify_diet, v0.SILENT_DECIDE]}, clock=v0.utcnow)
    seen = await _night(tmp_path, agent)
    assert [check.name for check in run_checks(seen) if not check.ok] == []
    commands = [entry for entry in seen.ledger if entry["kind"] == "command"]
    outcomes = [entry for entry in seen.ledger if entry["kind"] == "outcome"]
    assert commands
    assert {o["command_id"] for o in outcomes} >= {c["command_id"] for c in commands}
    metrics = measure(seen)
    assert metrics["model_calls"] == len(agent.requests) > 0
    assert metrics["commands"] == len(commands)
    imported = 2 + len(scenario.HISTORY_FILES)  # import.started, an import.item each, finished
    assert metrics["events"] == len(outcomes) + imported + 3
    assert set(seen.phases) == {"history", "operations"}
    # The night reports how often the flow policy blocked (#437); the fake agent is local.
    assert seen.status["flow"]["holds"] is not None
    assert metrics["engine_refusals"] == 0


def _ask_inbox(options: list[str] | None) -> Any:
    """A Commander that asks the user one question in the PPMA inbox, then stays silent (#758)."""
    asked = False

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal asked
        if asked:
            return v0.SILENT_DECIDE
        asked = True
        args: dict[str, Any] = {"question": "Move the run to Saturday?"}
        if options is not None:
            args["options"] = options
        ask = {
            "target": INBOX_APP,
            "type": "ui.ask",
            "args": args,
            "about": [],
            "confidence": 0.9,
            "reason": "the choice is the user's",
            "expires_at": None,
        }
        return v0.decide([ask])

    return answer


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["Saturday", "Keep Friday"], {"answer": "Saturday", "option_index": 0}),
        (None, {"answer": "Yes, go ahead with what you suggest.", "option_index": None}),
    ],
)
async def test_a_question_to_the_inbox_is_answered_and_the_night_passes(
    tmp_path: Path, options: list[str] | None, expected: dict[str, Any]
) -> None:
    agent = FakeAgent({"command.decide": _ask_inbox(options)}, clock=v0.utcnow)
    seen = await _night(tmp_path, agent)
    assert [check.name for check in run_checks(seen) if not check.ok] == []
    (ask,) = [e for e in seen.ledger if e["kind"] == "command" and e["type"] == "ui.ask"]
    assert ask["target"] == INBOX_APP
    (outcome,) = [
        e
        for e in seen.ledger
        if e.get("command_id") == ask["command_id"] and e["kind"] == "outcome"
    ]
    assert outcome["source_app"] == INBOX_APP
    assert (outcome["status"], outcome["path"]) == ("executed", "asked")
    assert outcome["result"] == expected


@pytest.mark.anyio
async def test_without_the_inbox_user_the_question_stalls_the_night(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def away(self: apps.InboxUser, app: Any) -> None:
        return None

    monkeypatch.setattr(apps.InboxUser, "sweep", away)
    agent = FakeAgent({"command.decide": _ask_inbox(["Saturday"])}, clock=v0.utcnow)
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=agent,
        inference="record",
        cassette=tmp_path / "night.cassette.json",
    )
    async with app.router.lifespan_context(app):
        seen = await driver.play(app, stall_seconds=1.0, phase_timeout=60.0, drain_timeout=0.5)
    failed = {check.name for check in run_checks(seen) if not check.ok}
    assert {"no_stall", "ends_idle"} <= failed, failed


@pytest.mark.anyio
async def test_the_meal_photo_reaches_the_model_as_an_image(tmp_path: Path) -> None:
    agent = FakeAgent({}, clock=v0.utcnow)
    await _night(tmp_path, agent)
    expected = scenario.operations(v0.utcnow())[0]
    photo = [
        request
        for request in agent.requests
        if (v0.block(request, "EVENT") or {}).get("id") == expected.id
    ]
    gate_and_extract = [r for r in photo if r.task in ("ingest.gate", "ingest.extract")]
    assert {r.task for r in gate_and_extract} == {"ingest.gate", "ingest.extract"}
    for request in gate_and_extract:
        assert [a.mime_type for a in request.attachments] == ["image/jpeg"]
        assert request.attachments[0].uri == expected.resources[0].uri
    event = v0.block(gate_and_extract[0], "EVENT") or {}
    assert event["type"] == "diet.meal_logged"
    assert event["payload"]["kcal"] == 620  # the app digested the photo; PPMA reads its record
    for request in photo:  # #370: the photo is the attachment, never base64 in the prompt
        assert all("base64," not in block.content for block in request.context)


@pytest.mark.anyio
async def test_the_history_files_reach_batch_intake_as_attachments(tmp_path: Path) -> None:
    agent = FakeAgent({}, clock=v0.utcnow)
    await _night(tmp_path, agent)
    (extract,) = v0.requests_for(agent, "ingest.batch_extract")
    assert [a.name for a in extract.attachments] == [name for name, _, _ in scenario.HISTORY_FILES]
    assert {a.mime_type for a in extract.attachments} == {"application/json"}
    assert all((a.uri or "").startswith("files://sha256/") for a in extract.attachments)


@pytest.mark.anyio
async def test_a_commander_that_always_fails_fails_the_night(tmp_path: Path) -> None:
    agent = FakeAgent({"command.decide": PermanentInferenceError("broken")}, clock=v0.utcnow)
    seen = await _night(tmp_path, agent)
    failed = {check.name for check in run_checks(seen) if not check.ok}
    assert failed == {"failed_triggers", "failed_asks"}
    failures = [entry for entry in seen.ledger if entry["kind"] == "failure"]
    metrics = measure(seen)
    assert metrics["failed_decisions"] >= len(failures)
    assert metrics["failed_asks"] > 0
    assert metrics["model_calls"] == len(agent.requests), "a failed ask's call is counted too"


def test_the_cli_writes_a_report_and_compares_the_next_night(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()  # as in the checkout: `make soak` marks its data synthetic
    args = ["--agent", "fake", "--synthetic", "--out", str(tmp_path), "--stall-seconds", "5"]
    args += ["--phase-timeout", "60"]
    assert main(args) == 0
    assert main(args) == 0
    reports = sorted(p for p in tmp_path.glob("soak-*.json") if ".cassette" not in p.name)
    assert len(reports) == 2, reports
    first, second = (json.loads(path.read_text()) for path in reports)
    assert first["passed"]
    assert first["previous"] is None
    assert second["previous"] == str(reports[0])
    assert second["comparison"]["breaches"] == []
    assert Path(second["run"]["cassette"]).is_file()
    # The night records the driver bounds it ran with (#564 F10).
    assert (first["run"]["phase_timeout"], first["run"]["drain_timeout"]) == (60.0, 1800.0)


def test_the_driver_bounds_follow_the_configured_ask_limit() -> None:
    """#564 F10: a slow model is not timed out by the driver's own phase and drain caps."""
    default = _parser().parse_args(["--agent", "fake"])
    assert (_stall_seconds(default), _phase_seconds(default), _drain_seconds(default)) == (
        600.0,
        3600.0,
        1800.0,
    )
    slow = _parser().parse_args(["--agent", "fake", "--agent-timeout", "600"])
    assert (_stall_seconds(slow), _phase_seconds(slow), _drain_seconds(slow)) == (
        1320.0,
        12000.0,
        6000.0,
    )
    # A flag still wins over the derived bound.
    explicit = _parser().parse_args(
        [
            "--agent",
            "fake",
            "--agent-timeout",
            "600",
            "--stall-seconds",
            "5",
            "--phase-timeout",
            "60",
            "--drain-timeout",
            "30",
        ]
    )
    assert (_stall_seconds(explicit), _phase_seconds(explicit), _drain_seconds(explicit)) == (
        5.0,
        60.0,
        30.0,
    )


@pytest.mark.anyio
async def test_a_stand_in_that_dies_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = apps.StandInApp.run

    async def dies(self: apps.StandInApp, app: Any) -> None:
        if self.name != "calendar":
            await run(self, app)
            return
        self.connected.set()
        raise RuntimeError("calendar fell over")

    monkeypatch.setattr(apps.StandInApp, "run", dies)
    seen = await _night(tmp_path, FakeAgent({}, clock=v0.utcnow))
    assert "calendar: stream reader failed: RuntimeError('calendar fell over')" in seen.problems
    assert "driver_problems" in {check.name for check in run_checks(seen) if not check.ok}


@pytest.mark.anyio
async def test_a_settle_that_never_answers_ends_the_night_with_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    post_json = driver._post_json

    async def hangs(app: Any, path: str, body: Any) -> Any:
        if path.startswith("/_local/settle"):
            await asyncio.Event().wait()
        return await post_json(app, path, body)

    monkeypatch.setattr(driver, "_post_json", hangs)
    monkeypatch.setattr(driver, "CLIENT_MARGIN_S", 0.2)
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=FakeAgent({}, clock=v0.utcnow),
        inference="record",
        cassette=tmp_path / "night.cassette.json",
    )
    async with app.router.lifespan_context(app):
        seen = await driver.play(app, stall_seconds=5.0, phase_timeout=60.0, drain_timeout=0.1)
    assert any("/_local/settle" in p and "did not answer" in p for p in seen.problems)
    assert seen.ledger, "the night is still read and reported"


@pytest.mark.anyio
async def test_an_import_that_never_answers_is_a_problem_not_a_hang(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.api import helpers

    request = helpers.request

    async def hangs(app: Any, method: str, path: str, **kwargs: Any) -> Any:
        if path.startswith("/_local/imports"):
            await asyncio.Event().wait()
        return await request(app, method, path, **kwargs)

    monkeypatch.setattr(helpers, "request", hangs)
    monkeypatch.setattr(driver, "CLIENT_MARGIN_S", 0.2)
    seen = await _night(tmp_path, FakeAgent({}, clock=v0.utcnow))
    assert any("/_local/imports did not answer" in problem for problem in seen.problems)


@pytest.mark.anyio
async def test_a_night_past_its_call_cap_stops_and_fails(tmp_path: Path) -> None:
    agent = FakeAgent({}, clock=v0.utcnow)
    app = build(
        "default",
        data_dir=tmp_path / "data",
        agent_instance=agent,
        inference="record",
        cassette=tmp_path / "night.cassette.json",
        max_calls=2,
    )
    async with app.router.lifespan_context(app):
        seen = await driver.play(app, **FAST)
    assert len(agent.requests) == 2, "no ask past the cap reaches the agent"
    assert "operations skipped: the night's call cap was hit" in seen.problems
    assert "operations" not in seen.phases
    checks = {check.name: check for check in run_checks(seen)}
    assert not checks["call_cap"].ok
    assert "the cap of 2 model calls was hit" in checks["call_cap"].details[0]


def test_the_previous_night_is_one_of_the_same_agent_and_model(tmp_path: Path) -> None:
    base = ["--agent", "fake", "--out", str(tmp_path), "--stall-seconds", "5"]
    base += ["--phase-timeout", "60"]
    assert main([*base, "--agent-model", "m1"]) == 0
    assert main([*base, "--agent-model", "m2"]) == 0
    assert main([*base, "--agent-model", "m1"]) == 0
    reports = sorted(p for p in tmp_path.glob("soak-*.json") if ".cassette" not in p.name)
    _, second, third = (json.loads(path.read_text()) for path in reports)
    assert second["previous"] is None, "a new model starts a new baseline"
    assert third["previous"] == str(reports[0])
    assert third["run"]["agent_model"] == "m1"


@pytest.mark.parametrize(
    ("mode", "status", "quiet"),
    [
        ("first_option", {"state": "idle"}, True),
        ("silent", {"state": "idle"}, True),
        (
            "first_option",
            {"state": "waiting", "waiting_for": [{"target": "inbox", "type": "ui.ask"}]},
            False,
        ),
        (
            "silent",
            {"state": "waiting", "waiting_for": [{"target": "inbox", "type": "ui.ask"}]},
            True,
        ),
        (
            "silent",
            {"state": "waiting", "waiting_for": [{"target": "diet", "type": "diet.log"}]},
            False,
        ),
        ("silent", {"state": "waiting", "waiting_for": []}, False),
        ("silent", {"state": "working"}, False),
    ],
)
def test_a_silent_users_open_question_is_where_ppma_rests(
    mode: str, status: dict[str, Any], quiet: bool
) -> None:
    """A scenario case's ``inbox_user: silent`` never answers; waiting on it is settled (#1785)."""
    night = driver.Night(None, user=apps.InboxUser(mode=mode), apps={}, manifests=(), **FAST)
    assert night._quiet(status) is quiet
