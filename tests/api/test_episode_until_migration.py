"""The owner's one-time ``until`` backfill for app episodes (#1148): model-free, once, narrow."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ppma.core import records
from ppma.core.facade.episode_until import LIFETIME, MIGRATION, MIN_DELAY
from ppma.core.ingestor.proposal import until_timer_key
from ppma.core.ingestor.surfaces import load_entries
from ppma.core.surface.entry import Origin, Tier
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import system_helpers as v0
from tests.api.test_restart import NoModel, serving
from tests.core.ingestor.helpers import NOW, at, entry


@pytest.mark.anyio
async def test_app_episodes_get_one_until_once_and_nothing_else_changes(tmp_path: Path) -> None:
    data = tmp_path / "data"
    no_model = NoModel()
    seeded = {
        # the target: an app's episode with no until, kept as a profile entry
        "ep": entry(
            "ep", category="episode", origin=Origin.APP, source_app="code", tier=Tier.PROFILE
        ),
        # rule 10 still holds for everything else
        "fact": entry("fact", origin=Origin.APP, source_app="code", tier=Tier.PROFILE),
        "mine": entry("mine", category="episode", origin=Origin.USER, tier=Tier.PROFILE),
        "ended": entry(
            "ended", category="episode", origin=Origin.APP, source_app="code", until=at(48)
        ),
    }
    async with serving(data, no_model) as app:
        state = v0.state_of(app)
        assert isinstance(state, SqliteStateStore)
        provenance = CommitProvenance("test", "seed", None, (), NOW)
        await state.commit(
            records.SYSTEM_SPACE, [StateChange(f"spaces/{v0.SPACE}", {})], provenance
        )
        await state.commit(
            v0.SPACE,
            [
                StateChange(f"surface/entries/{key}", item.model_dump(mode="json"))
                for key, item in seeded.items()
            ],
            provenance,
        )

    started = datetime.now(UTC)
    async with serving(data, no_model) as app:
        state = v0.state_of(app)
        loaded = await load_entries(state, v0.SPACE)
        ep = loaded["ep"]
        assert ep.tier is Tier.SITUATION
        assert ep.until is not None
        assert ep.until >= max(seeded["ep"].times.first_seen + LIFETIME, started + MIN_DELAY)
        timer = await state.get(v0.SPACE, until_timer_key("ep"))
        assert timer is not None
        assert timer.value["status"] == "pending"
        assert timer.value["due_at"] == ep.until.isoformat()
        for key in ("fact", "mine", "ended"):
            assert loaded[key].model_dump(mode="json") == seeded[key].model_dump(mode="json"), key
        marker = await state.get(v0.SPACE, MIGRATION)
        assert marker is not None
        assert marker.value == {"complete": True, "episodes": 1}
        decisions = [
            value
            for value in (await v0.records(app, "decisions/")).values()
            if any(ref.get("kind") == "migration" for ref in value.get("basis", []))
            and "#1148" in str(value.get("rationale"))
        ]
        assert len(decisions) == 1
        first_until = ep.until

    async with serving(data, no_model) as app:
        loaded = await load_entries(v0.state_of(app), v0.SPACE)
        assert loaded["ep"].until == first_until, "the backfill runs once"
    assert not no_model.requests
    assert started - timedelta(days=1) < datetime.now(UTC)


def test_only_episodes_from_before_the_cutoff_qualify() -> None:
    # One-time by construction: an episode made after #1158 is never given an until by it.
    from ppma.core.facade.episode_until import CUTOFF, eligible

    old = entry("old", category="episode", origin=Origin.APP, source_app="code")
    assert old.times.first_seen < CUTOFF
    assert eligible(old)
    later = old.model_copy(
        update={"times": old.times.model_copy(update={"first_seen": CUTOFF + timedelta(hours=1)})}
    )
    assert not eligible(later)


def test_episodes_past_their_natural_end_leave_one_a_minute() -> None:
    # #1178 F1: a late start must not put every old episode's exit check on one instant.
    from ppma.core.facade.episode_until import STAGGER, due

    old = entry("old", category="episode", origin=Origin.APP, source_app="code")
    now = old.times.first_seen + LIFETIME + timedelta(days=30)
    assert due(old, now, 0) == now + MIN_DELAY
    assert due(old, now, 3) == now + MIN_DELAY + 3 * STAGGER
    fresh_now = old.times.first_seen + timedelta(days=1)
    assert due(old, fresh_now, 5) == old.times.first_seen + LIFETIME, "no stagger when ahead"
