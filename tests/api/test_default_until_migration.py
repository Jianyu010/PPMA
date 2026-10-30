"""The one-time ``until`` backfill for open situations (#1279): model-free, once, narrow."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.core import records
from ppma.core.facade.default_until import MIGRATION, STAGGER
from ppma.core.ingestor.applying import DEFAULT_SITUATION_TTL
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
async def test_open_situations_get_the_cores_default_once_and_nothing_else_changes(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    no_model = NoModel()
    seeded = {
        # the targets: situations with no until that no app's rule 10 holds
        "sit": entry("sit"),
        "old": entry("old", text="Dentist on Thursday"),
        # rule 10 still holds for an app's record
        "app": entry("app", origin=Origin.APP, source_app="code"),
        # a profile carries no end, and a stated end stands
        "profile": entry("profile", tier=Tier.PROFILE),
        "ended": entry("ended", until=at(48)),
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
        ends = []
        for key in ("sit", "old"):
            situation = loaded[key]
            assert situation.until is not None
            assert situation.until_default, "the Core marks its own end (#1279 review F2)"
            assert situation.times == seeded[key].times, (
                "the backfill moves no last_changed: a plan must not read the Core's end as a "
                "change to the entry and report a stale gap at upgrade (#1279 review F5)"
            )
            ends.append(situation.until)
            timer = await state.get(v0.SPACE, until_timer_key(key))
            assert timer is not None
            assert timer.value["status"] == "pending"
            assert timer.value["due_at"] == situation.until.isoformat()
        assert min(ends) >= started + DEFAULT_SITUATION_TTL
        assert max(ends) - min(ends) == STAGGER, "the ends are staggered a minute apart"
        for key in ("app", "profile", "ended"):
            assert loaded[key].model_dump(mode="json") == seeded[key].model_dump(mode="json"), key
        marker = await state.get(v0.SPACE, MIGRATION)
        assert marker is not None
        assert marker.value == {"complete": True, "situations": 2}
        decisions = [
            value
            for value in (await v0.records(app, "decisions/")).values()
            if any(ref.get("kind") == "migration" for ref in value.get("basis", []))
            and "#1279" in str(value.get("rationale"))
        ]
        assert len(decisions) == 1
        first_until = loaded["sit"].until

    async with serving(data, no_model) as app:
        loaded = await load_entries(v0.state_of(app), v0.SPACE)
        assert loaded["sit"].until == first_until, "the backfill runs once"
    assert not no_model.requests


def test_only_an_open_situation_no_app_owns_qualifies() -> None:
    from ppma.core.facade.default_until import eligible

    assert eligible(entry("sit"))
    assert not eligible(entry("sit", origin=Origin.APP, source_app="code"))
    assert not eligible(entry("sit", tier=Tier.PROFILE))
    assert not eligible(entry("sit", until=at(48)))
    retired = entry("sit").model_copy(
        update={"lifecycle": entry("sit").lifecycle.model_copy(update={"state": "retired"})}
    )
    assert not eligible(retired)
