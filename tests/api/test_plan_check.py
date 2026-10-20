"""Core rule 16 (#909): a plan follows what it is about, and a dated commitment is kept.

Through the real API on the fake agent, as the rule tests do: a silent decide on a user
commitment gets one ``plan_check`` wake and then an unmet record; a plan about a replaced entry
is named in ``must_answer`` and an amend resolves it; a decision that amends a plan past its
entry's ``until`` creates the gap itself and gets one ``plan_check`` wake.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.decisions import Delta
from ppma.core.facade.wake import WakeInput, dedupe_markers
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import system_helpers as v0

ADD_BLOCK = "notes.add_block"


def _intake_commitment(until: datetime) -> Any:
    """An intake answer that observes the event's text as a commitment due ``until``."""

    def answer(request: AskRequest) -> dict[str, Any]:
        event = v0.block(request, "EVENT")
        text = str(event.get("payload", {}).get("text", ""))
        return v0.intake(
            v0.record(text, category="commitment"),
            apply=(v0.observe(0, confidence=1.0, until=until.isoformat()),),
        )

    return answer


def _intake_replace(until: datetime) -> Any:
    """An intake answer that supersedes the surface's first entry with a commitment due
    ``until`` (the user moving the reminder)."""

    def answer(request: AskRequest) -> dict[str, Any]:
        target = v0.external_ids(request)[0]
        return v0.intake(
            v0.record("moved", category="commitment"),
            apply=(
                {
                    "verb": "supersede",
                    "args": {
                        "entry": target,
                        "text": "Call mum Friday evening instead",
                        "confidence": 1.0,
                        "record": 0,
                        "until": until.isoformat(),
                    },
                    "reason": "moved to Friday",
                },
            ),
        )

    return answer


def _install(plan_id: str, at: datetime) -> Any:
    def answer(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "install",
                    "plan_id": plan_id,
                    "about": v0.external_ids(request)[:1],
                    "ends": None,
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": at.isoformat(),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                        }
                    ],
                }
            ],
            review="A reminder plan.",
        )

    return answer


def _amend(plan_id: str, at: datetime, about: list[str] | None = None) -> Any:
    def answer(request: AskRequest) -> dict[str, Any]:
        return v0.decide(
            plans=[
                {
                    "op": "amend",
                    "plan_id": plan_id,
                    "about": about if about is not None else v0.external_ids(request)[:1],
                    "steps": [
                        {
                            "step_id": "s1",
                            "kind": "effect",
                            "at": at.isoformat(),
                            "command": {"target": "notes", "type": ADD_BLOCK, "args": {}},
                        }
                    ],
                }
            ],
            review="The plan follows the entry.",
        )

    return answer


def _must_answer(request: AskRequest) -> list[str]:
    return list(v0.block(request, "WOKE_BY").get("must_answer", []))


async def _decide_count_stays(app: Any, agent: FakeAgent, count: int) -> None:
    """Wait out any in-flight round, then assert no further decide ask arrives."""

    async def reached() -> bool:
        return len(v0.requests_for(agent, "command.decide")) >= count

    await v0.wait_for(reached)
    await asyncio.sleep(0.3)
    assert len(v0.requests_for(agent, "command.decide")) == count


async def _plan_installed(app: Any, plan_id: str = "p1") -> bool:
    return f"surface/plans/{plan_id}" in await v0.records(app, "surface/plans/")


async def _marker(app: Any, key: str) -> dict[str, Any]:
    markers = await v0.records(app, "surface/plan_check/")
    return markers[f"surface/plan_check/{key}"]


async def _entry_id_by_text(app: Any, text: str) -> str:
    entries = await v0.records(app, "surface/entries/")
    for record in entries.values():
        if record["claim"]["text"] == text:
            return str(record["entry_id"])
    raise AssertionError(f"no entry holds {text!r}")


# ---------------------------------------------------------------- the commitment is kept


@pytest.mark.anyio
async def test_a_silent_decide_on_a_user_commitment_gets_one_plan_check_wake_then_unmet(
    tmp_path: Path,
) -> None:
    until = datetime.now(UTC) + timedelta(days=2)
    agent = FakeAgent(
        {
            "ingest.intake": _intake_commitment(until),
            "command.decide": [v0.SILENT_DECIDE, v0.SILENT_DECIDE],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event(
                "user.request", payload={"text": "Remind me to call my mother tomorrow evening"}
            ),
        )
        await _decide_count_stays(app, agent, 2)

        first, second = v0.requests_for(agent, "command.decide")[:2]
        lines = _must_answer(first)
        assert lines
        assert "no plan and no command keeping it" in lines[0]
        assert "mother tomorrow evening" in lines[0]
        assert v0.block(second, "WOKE_BY")["kinds"] == ["plan_check"]
        assert _must_answer(second), "the plan_check wake sees the line once more"

        entry_id = await _entry_id_by_text(app, "Remind me to call my mother tomorrow evening")
        # the marker's final state: rewoken by the first decision, then given up by the second
        marker = await _marker(app, f"uncovered:{entry_id}")
        assert marker["resolved"] is True
        assert marker["gave_up"] is True

        decisions = await v0.records(app, "decisions/")
        unmet = [
            ref
            for record in decisions.values()
            for ref in record["basis"]
            if ref["kind"] == "unmet" and str(ref["ref"]).startswith("plan_check.")
        ]
        assert unmet, decisions
        assert unmet[0]["ref"] == f"plan_check.uncovered:{entry_id}"
        assert unmet[0]["note"] == "still no plan after a second wake"
        # no third wake: the marker ended the matter
        await asyncio.sleep(0.2)
        assert len(v0.requests_for(agent, "command.decide")) == 2


# ---------------------------------------------------------------- the plan follows the entry


@pytest.mark.anyio
async def test_a_plan_about_a_replaced_entry_is_named_and_an_amend_resolves_it(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    tuesday, friday_step, friday_until = (
        now + timedelta(days=2),
        now + timedelta(days=5, hours=18),
        now + timedelta(days=5, hours=20),
    )
    agent = FakeAgent(
        {
            "ingest.intake": [_intake_commitment(tuesday), _intake_replace(friday_until)],
            "command.decide": [_install("p1", tuesday), _amend("p1", friday_step)],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event(
                "user.request", payload={"text": "Remind me to call my mother tomorrow evening"}
            ),
        )
        await v0.wait_for(lambda: _plan_installed(app))
        await v0.post(
            app, v0.event("user.request", payload={"text": "Move that reminder to Friday instead"})
        )
        await _decide_count_stays(app, agent, 2)

        first, second = v0.requests_for(agent, "command.decide")[:2]
        assert _must_answer(first), "the fresh commitment was uncovered until the install"
        lines = _must_answer(second)
        assert lines
        assert "plan p1" in lines[0]
        assert "replaced by" in lines[0]

        entry_id = await _entry_id_by_text(app, "Remind me to call my mother tomorrow evening")
        marker = await _marker(app, f"stale:p1:{entry_id}")
        assert marker["resolved"] is True
        assert "gave_up" not in marker
        # the amend answered the gap: no plan_check wake ever ran
        for request in v0.requests_for(agent, "command.decide"):
            assert "plan_check" not in v0.block(request, "WOKE_BY")["kinds"]


@pytest.mark.anyio
async def test_amending_a_plan_past_its_entrys_until_gets_one_plan_check_wake(
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    ends, first_step, later_step = (
        now + timedelta(hours=2),
        now + timedelta(hours=1),
        now + timedelta(hours=3),
    )
    agent = FakeAgent(
        {
            "ingest.intake": _intake_commitment(ends),
            "ingest.gate": {
                "verdict": "digest",
                "categories": ["fact"],
                "reason": "worth keeping",
            },
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0)),
            "command.decide": [
                _install("p1", first_step),
                _amend("p1", later_step),
                v0.SILENT_DECIDE,
            ],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event(
                "user.request", payload={"text": "Remind me to call my mother tomorrow evening"}
            ),
        )
        await v0.wait_for(lambda: _plan_installed(app))
        # an unrelated event wakes the Commander, which amends the plan past the entry's until
        await v0.post(app, v0.event("notes.page_saved", payload={"title": "A note"}))
        await _decide_count_stays(app, agent, 3)

        first, second, third = v0.requests_for(agent, "command.decide")[:3]
        assert _must_answer(first), "the fresh commitment was uncovered until the install"
        assert _must_answer(second) == [], "the amend created the gap, nothing showed it yet"
        assert v0.block(third, "WOKE_BY")["kinds"] == ["plan_check"]
        lines = _must_answer(third)
        assert lines
        assert "plan p1" in lines[0]
        assert "before the plan's next step" in lines[0]

        entry_id = await _entry_id_by_text(app, "Remind me to call my mother tomorrow evening")
        marker = await _marker(app, f"stale:p1:{entry_id}")
        assert marker["stamp"].endswith("|v2")
        assert marker["resolved"] is True
        assert marker["gave_up"] is True
        decisions = await v0.records(app, "decisions/")
        unmet = [
            ref
            for record in decisions.values()
            for ref in record["basis"]
            if ref["kind"] == "unmet" and str(ref["ref"]) == f"plan_check.stale:p1:{entry_id}"
        ]
        assert unmet
        await asyncio.sleep(0.2)
        assert len(v0.requests_for(agent, "command.decide")) == 3


@pytest.mark.anyio
async def test_a_plan_check_wake_finds_a_gap_whose_entry_is_missing(tmp_path: Path) -> None:
    """#971 review F4: a ``plan_check`` wake names the plan, so a gap whose entry is missing is
    shown on it even though no ref names an entry in state. An install drops unknown ids from
    ``about`` today, so the plan record is written as an older one could have been."""
    tuesday = datetime.now(UTC) + timedelta(days=2)
    agent = FakeAgent(
        {
            "ingest.intake": _intake_commitment(tuesday),
            "command.decide": [_install("p1", tuesday), v0.SILENT_DECIDE],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await v0.register(app, v0.manifest())
        await v0.post(
            app,
            v0.event(
                "user.request", payload={"text": "Remind me to call my mother tomorrow evening"}
            ),
        )
        await v0.wait_for(lambda: _plan_installed(app))
        await _decide_count_stays(app, agent, 1)
        plan = (await v0.records(app, "surface/plans/"))["surface/plans/p1"]
        store = app.state.views._state
        await store.commit(
            v0.SPACE,
            [StateChange("surface/plans/p1", {**plan, "about": [*plan["about"], "ghost"]})],
            CommitProvenance(
                actor="test", trigger="test", decision_id=None, basis=(), at=datetime.now(UTC)
            ),
        )

        await app.state.core._wake.run(
            v0.SPACE, trigger="test", extra=WakeInput(kinds=("plan_check",), refs=("ghost", "p1"))
        )

        second = v0.requests_for(agent, "command.decide")[1]
        lines = _must_answer(second)
        assert len(lines) == 1
        assert "plan p1" in lines[0]
        assert "about ghost, which is missing" in lines[0]
        marker = await _marker(app, "stale:p1:ghost")
        assert marker["rewoken"] is True


def test_one_marker_per_key_the_later_one_winning() -> None:
    """#971 review F3: a decision that answers a stale gap and makes it again as an overrun
    commits one marker for that key, the overrun's."""
    first = Delta(key="surface/plan_check/stale:p1:e1", value={"stamp": "a|v1", "resolved": True})
    later = Delta(key="surface/plan_check/stale:p1:e1", value={"stamp": "a|v2", "rewoken": True})
    assert dedupe_markers((first, later)) == (later,)
