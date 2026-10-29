"""#160: a take with shadow runs on records joined labels and decides exactly as without them.

The issue's acceptance: "with shadow mode on, a scenario take produces the joined records, the
same decisions as with shadow mode off, and a cost within the cap". The take here is the real
API path — one posted event digested, extracted and decided — run twice, once with
``PPMA_SHADOW`` unset and once with it on over the same scripted answers.
"""

import asyncio
import re
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap.shadow import ShadowRecords
from ppma.core.facade import SCHEDULING_NOOPS
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.shadow import ShadowRecord
from ppma.storage.adapters.shadow_log import SqliteShadowLog
from tests.api import system_helpers as v0

GATE: dict[str, Any] = {"verdict": "digest", "categories": ["fact"], "reason": "worth keeping"}
"""A gate verdict that digests every event: each event is one question worth shadowing."""

CAP_USD = 0.02
PER_ASK_USD = 0.01
"""Two shadows' worth of budget, so the cap — not the traffic — bounds the labels."""

_ULID = re.compile(r"\b01[0-9A-HJKMNP-TV-Z]{24}\b")
"""The Core's ids are minted per run, so the two takes' rationales differ only by these."""


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.gate": GATE,
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0)),
            "command.decide": v0.SILENT_DECIDE,
        },
        clock=v0.utcnow,
    )


async def _decisions(app: Any, expected: int) -> list[tuple[str, str]]:
    """The take's decisions as (kind, rationale), with the Core's ids and times left out.

    Waits until the take produced at least ``expected`` decisions and then until the list stops
    growing, so the comparison against the un-shadowed run sees a finished take rather than a
    still-running one. Known scheduling-only NOOPs follow lane interleaving and are excluded;
    semantic NOOPs, commands, their counts and their rationales remain in the comparison.
    """
    settled: list[tuple[str, str]] = []
    for _ in range(500):
        found = await v0.records(app, "decisions/")
        current = sorted(
            (str(value["kind"]), _ULID.sub("<id>", str(value["rationale"])))
            for value in found.values()
            if not (value["kind"] == "noop" and value.get("rationale") in SCHEDULING_NOOPS)
        )
        if len(current) >= expected and current == settled:
            return current
        settled = current
        await asyncio.sleep(0.02)
    raise AssertionError(f"the take never settled at {expected} decisions: {settled}")


async def _labels(store: SqliteShadowLog, *, expected: int) -> tuple[ShadowRecord, ...]:
    """The labels once the background shadows have written them; they run off the ask path."""
    labels: tuple[ShadowRecord, ...] = ()
    for _ in range(250):
        labels = await ShadowRecords(store).recent(limit=50)
        if len(labels) >= expected:
            return labels
        await asyncio.sleep(0.02)
    return labels


async def _take(root: Path, events: int) -> tuple[list[tuple[str, str]], list[str]]:
    """Post ``events`` events through the API; return the decisions and the event ids."""
    async with v0.v0_backend(root, _agent()) as app:
        await v0.register(app, v0.manifest())
        posted = [
            v0.event("notes.page_saved", payload={"title": f"note {index}"})
            for index in range(events)
        ]
        # Compare the same trace, including Commander wake boundaries. Posting all three
        # together lets shadow I/O alter burst coalescing, so one take can legitimately have
        # an extra semantic silence decision (#1882). Do not filter that decision out.
        for message in posted:
            await v0.post(app, message)
            assert await app.state.runtime.settle(timeout=10), "each event must finish its wake"
        return await _decisions(app, expected=events), [message.id for message in posted]


@pytest.mark.anyio
async def test_a_take_with_shadow_run_on_records_labels_without_changing_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#160's acceptance, end to end: the same take, with and without the shadow edge."""
    monkeypatch.delenv("PPMA_SHADOW", raising=False)
    decisions_off, _ = await _take(tmp_path / "off", events=3)

    monkeypatch.setenv("PPMA_SHADOW", "1")
    monkeypatch.setenv("PPMA_SHADOW_TASKS", "ingest.gate")
    monkeypatch.setenv("PPMA_SHADOW_RATE", "1")
    monkeypatch.setenv("PPMA_SHADOW_CAP_USD", str(CAP_USD))
    monkeypatch.setenv("PPMA_SHADOW_PER_ASK_USD", str(PER_ASK_USD))
    decisions_on, event_ids = await _take(tmp_path / "on", events=3)

    assert decisions_on == decisions_off, "shadowing never changes what the Core decided"

    expected = int(CAP_USD / PER_ASK_USD)
    store = SqliteShadowLog(tmp_path / "on" / "data" / "ppma.sqlite")
    try:
        records = await _labels(store, expected=expected)
    finally:
        await store.close()
    assert len(records) == expected, "the cap pays for exactly this many labels, not fewer"
    for record in records:
        assert record.task == "ingest.gate"
        assert record.correlation in event_ids, "each record is joined to the event it asked about"
        assert record.s1 is not None
        assert record.s1.json == GATE, "the record keeps the live answer"
        assert record.s2 is not None
        assert record.s2.failure is None, "the shadow answered rather than failing"
        assert record.s2.json == record.s1.json, "the same question was asked of both engines"
    assert len(records) * PER_ASK_USD <= CAP_USD, "and the shadow never spends past its cap"


@pytest.mark.anyio
async def test_shadowing_is_off_unless_the_deployment_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deployment that sets nothing opens no shadow store, so a take records no labels."""
    monkeypatch.delenv("PPMA_SHADOW", raising=False)
    _, _ = await _take(tmp_path, events=1)
    store = SqliteShadowLog(tmp_path / "data" / "ppma.sqlite")
    try:
        assert await ShadowRecords(store).recent() == ()
    finally:
        await store.close()


@pytest.mark.anyio
@pytest.mark.parametrize("rationale", sorted(SCHEDULING_NOOPS))
async def test_decision_comparison_keeps_business_noops_and_commands(
    monkeypatch: pytest.MonkeyPatch, rationale: str
) -> None:
    found = {
        "wake": {"kind": "noop", "rationale": rationale},
        "semantic": {"kind": "noop", "rationale": "The user chose not to act."},
        "command": {"kind": "issue_command", "rationale": rationale},
    }

    async def records(*args: Any, **kwargs: Any) -> dict[str, dict[str, str]]:
        return found

    monkeypatch.setattr(v0, "records", records)
    assert await _decisions(None, expected=1) == sorted(
        [
            ("noop", "The user chose not to act."),
            ("issue_command", rationale),
        ]
    )
