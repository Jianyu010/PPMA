"""The system flows recorded once and replayed every night with no model call (PPMA#324).

- ``test_the_flows_record_then_replay_on_the_fake_agent`` (tier 1): the driver is replayable —
  a take recorded on the fake agent replays with no live call and no miss.
- ``test_the_recorded_system_flows_replay`` (``-m replay``, the nightly, ``make replay-system``):
  replays ``ci/cassettes/system.json``, recorded from the live agent. It fails on a replay miss
  (a prompt, rendering, schema or flow changed: re-record), on a live call, or on a flow check.
- ``test_record_the_system_flows`` (``-m live`` with ``PPMA_RECORD_SYSTEM=1``,
  ``make record-system``): records the flows live into a fresh cassette, replays it to prove it
  is complete, then replaces ``ci/cassettes/system.json`` and prints the cost.
"""

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from ppma.bootstrap import build
from tests.replay import flows

CASSETTE = Path(__file__).resolve().parents[2] / "ci" / "cassettes" / "system.json"
MODEL = os.environ.get("PPMA_AGENT_MODEL", "claude-sonnet-5-5")
REPLAY_TIMEOUT = 60.0
LIVE_TIMEOUT = 600.0


async def _replay(cassette: Path, sandbox: Path, *, agent: str) -> dict[str, dict[str, Any]]:
    app = build("demo", sandbox_root=sandbox, agent=agent, inference="replay", cassette=cassette)
    async with app.router.lifespan_context(app):
        tallies = await flows.play(app, timeout=REPLAY_TIMEOUT)
    print("\n" + flows.summary(tallies))
    for name, tally in tallies.items():
        assert tally["misses"] == 0, (name, tally)
        assert tally["live"]["asks"] == 0, (name, tally)
        assert tally["hits"]["asks"] > 0, (name, tally)
    return tallies


@pytest.mark.anyio
async def test_the_flows_record_then_replay_on_the_fake_agent(tmp_path: Path) -> None:
    cassette = tmp_path / "system.json"
    app = build(
        "demo", sandbox_root=tmp_path / "rec", agent="fake", inference="record", cassette=cassette
    )
    async with app.router.lifespan_context(app):
        recorded = await flows.play(app, timeout=REPLAY_TIMEOUT)
    replayed = await _replay(cassette, tmp_path / "rep", agent="fake")
    for name, tally in recorded.items():
        assert tally["hits"]["asks"] == 0, "a fresh cassette answers nothing from earlier"
        assert replayed[name]["hits"]["asks"] == tally["live"]["asks"]
        assert replayed[name]["tasks"] == {
            task: {"live": 0, "hits": counts["live"]} for task, counts in tally["tasks"].items()
        }


@pytest.mark.replay
@pytest.mark.anyio
async def test_the_recorded_system_flows_replay(tmp_path: Path) -> None:
    assert CASSETTE.is_file(), f"no recording at {CASSETTE}: run `make record-system`"
    await _replay(CASSETTE, tmp_path, agent="claude-code")


@pytest.mark.live
@pytest.mark.skipif(
    os.environ.get("PPMA_RECORD_SYSTEM") != "1",
    reason="re-records ci/cassettes/system.json; run `make record-system`",
)
@pytest.mark.anyio
async def test_record_the_system_flows(tmp_path: Path) -> None:
    fresh = tmp_path / "system.json"
    app = build(
        "demo",
        sandbox_root=tmp_path / "rec",
        agent="claude-code",
        agent_model=MODEL,
        inference="record",
        cassette=fresh,
    )
    async with app.router.lifespan_context(app):
        tallies = await flows.play(app, timeout=LIVE_TIMEOUT)
    print("\n" + flows.summary(tallies))
    await _replay(fresh, tmp_path / "rep", agent="claude-code")
    CASSETTE.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fresh, CASSETTE)
    print(f"[record] wrote {CASSETTE}")
