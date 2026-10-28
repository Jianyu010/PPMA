"""#160: a scenario (soak) night with shadow on records the joined labels and tells the same story.

The issue's acceptance is a *scenario take*: "with shadow mode on, a scenario take produces the
joined records, the same decisions as with shadow mode off, and a cost within the cap". The
scenario is the nightly's four-app night, played by ``tests/soak/driver.py``, so this runs it twice
through ``build`` — once with ``PPMA_SHADOW`` unset and once on — over the same scripted engine.

Two nights are not bit-identical: which event a folding wake takes, and so how many surface
``update_state`` decisions and known scheduling NOOPs it commits, follows the lanes'
interleaving (the same scheduling nondeterminism ``test_replay_night_158`` names). The
comparison is on the night's business story — the same import and issued command into the same
app — while the shadow's own records are read back from the night's store.
"""

from pathlib import Path
from typing import Any

import pytest

import ppma.bootstrap.wiring as wiring
from ppma.bootstrap import build
from ppma.bootstrap.shadow import ShadowRecords
from ppma.core.facade import SCHEDULING_NOOPS
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import AskRequest
from ppma.storage.adapters.shadow_log import SqliteShadowLog
from tests.api import system_helpers as v0
from tests.soak import driver, scenario
from tests.soak.checks import run_checks

FAST = {"stall_seconds": 5.0, "phase_timeout": 90.0, "drain_timeout": 30.0}
"""A night that is played quickly: the scripted engine answers at once, so only deadlocks wait."""

CAP_USD = 0.05
PER_ASK_USD = 0.01
"""Five shadows' worth of budget: the night asks fewer distinct gate questions than that."""

SHADOW_ENV = (
    ("PPMA_SHADOW", "1"),
    ("PPMA_SHADOW_TASKS", "ingest.gate"),
    ("PPMA_SHADOW_RATE", "1"),
    ("PPMA_SHADOW_CAP_USD", str(CAP_USD)),
    ("PPMA_SHADOW_PER_ASK_USD", str(PER_ASK_USD)),
)


def _engine(*, clock: Any) -> FakeAgent:
    """The night's engine: a real command, one dispatch, and no model text (#158's script)."""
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
            "ingest.extract": v0.extract(),
            "ingest.intake": v0.intake(),
            "command.decide": decide,
            "mission.run": report,
        },
        clock=clock,
    )


async def _night(
    root: Path, monkeypatch: pytest.MonkeyPatch, *, shadow: bool
) -> tuple[Any, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Play one night on a fresh data directory; the observation, its decisions and its messages."""
    for name, value in SHADOW_ENV:
        if shadow:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(wiring, "FakeAgent", _engine)
    app = build(
        "default",
        data_dir=root,
        agent="fake",
        inference="record",
        cassette=root / "night.cassette.json",
        synthetic=True,
    )
    async with app.router.lifespan_context(app):
        observed = await driver.play(app, **FAST)
        decisions = await v0.records(app, "decisions/", scenario.SPACE)
        messages = {
            message.id: message.model_dump(mode="json")
            for message in await v0.ledger_messages(app, scenario.SPACE)
        }
    return observed, decisions, messages


def _issued(decisions: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """Business decisions, excluding surface bookkeeping and known scheduling-only NOOPs."""
    return sorted(
        (str(value["kind"]), str(value.get("target")))
        for value in decisions.values()
        if str(value["kind"]) != "update_state"
        and not (value["kind"] == "noop" and value.get("rationale") in SCHEDULING_NOOPS)
    )


@pytest.mark.parametrize("rationale", sorted(SCHEDULING_NOOPS))
def test_business_comparison_ignores_only_known_scheduling_noops(rationale: str) -> None:
    command = {"kind": "issue_command", "target": "diet", "rationale": rationale}
    semantic = {"kind": "noop", "rationale": "The user chose not to act."}
    business = {"command": command, "semantic": semantic}
    with_scheduling = {**business, "wake": {"kind": "noop", "rationale": rationale}}
    assert _issued(with_scheduling) == _issued(business)
    assert _issued(business) != _issued({"command": command})
    assert _issued(business) != _issued({"semantic": semantic})
    assert _issued({"command": command}) != _issued({"command": {**command, "target": "calendar"}})
    assert _issued({"command": command}) != _issued({"command": command, "duplicate": command})


@pytest.mark.anyio
async def test_a_soak_night_with_shadow_on_records_labels_and_keeps_its_story(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#160's "Done when", on the scenario path the nightly actually plays."""
    plain_observed, plain_decisions, _ = await _night(tmp_path / "off", monkeypatch, shadow=False)
    shadow_observed, shadow_decisions, shadow_messages = await _night(
        tmp_path / "on", monkeypatch, shadow=True
    )

    failed = [check for check in run_checks(shadow_observed) if not check.ok]
    assert not failed, f"shadowing broke the night: {failed!r}"
    assert not [check for check in run_checks(plain_observed) if not check.ok]
    assert _issued(shadow_decisions) == _issued(plain_decisions), (
        "shadowing never changes what the Core decided"
    )
    assert [row for row in _issued(shadow_decisions) if row[0] == "issue_command"], (
        "the night issues its one command either way"
    )
    kinds = {str(entry.get("kind")) for entry in shadow_observed.ledger}
    assert {"command", "outcome"} <= kinds, "the story still runs to an outcome"
    assert (
        set(shadow_observed.phases)
        == set(plain_observed.phases)
        == {
            "history",
            "operations",
        }
    )

    store = SqliteShadowLog(tmp_path / "on" / "ppma.sqlite")
    try:
        records = await ShadowRecords(store).recent(limit=100)
    finally:
        await store.close()
    assert records, "the night's gate questions were asked again and recorded"
    for record in records:
        assert record.task == "ingest.gate"
        assert record.correlation in shadow_messages, (
            "each record names the event the question asked about"
        )
        assert record.s1 is not None
        assert record.s2 is not None
        assert record.s2.failure is None, "the shadow answered rather than failing"
        assert record.s2.json == record.s1.json, "both engines were asked the same question"
    assert len(records) * PER_ASK_USD <= CAP_USD, "the shadow's own cap bounds what it spends"


@pytest.mark.anyio
async def test_a_soak_night_that_does_not_opt_in_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI's night sets nothing, so it wraps nothing and writes no labels."""
    _, decisions, _ = await _night(tmp_path, monkeypatch, shadow=False)
    assert decisions, "the night ran"
    store = SqliteShadowLog(tmp_path / "ppma.sqlite")
    try:
        assert await ShadowRecords(store).recent() == ()
    finally:
        await store.close()
