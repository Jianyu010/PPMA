"""An old SQLite space upgrades its history without model calls or surface changes (#294)."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from ppma.core import records
from ppma.core.decisions import BasisRef, DecisionKind
from ppma.core.history import EVIDENCE, LINKS, evidence_for
from ppma.core.ingestor.surfaces import load_entries
from ppma.core.skeleton.explain import explain
from ppma.core.skeleton.nodes import decision_node, entry_node
from ppma.core.surface.render import render_entry
from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.api import system_helpers as v0
from tests.api.test_restart import NoModel, serving
from tests.core.ingestor.helpers import DECISION, NOW
from tests.core.test_history import historical


@pytest.mark.anyio
async def test_legacy_history_migration_is_atomic_model_free_and_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    no_model = NoModel()
    item = historical(3)
    async with serving(data, no_model) as app:
        state = v0.state_of(app)
        assert isinstance(state, SqliteStateStore)
        provenance = CommitProvenance("test", "seed", None, (), NOW)
        decision = decision_node(
            DECISION,
            "update_state",
            "remember",
            at=NOW,
            caused_by="event-000000",
            relied_on=("e1",),
        )
        await state.commit(
            records.SYSTEM_SPACE, [StateChange(f"spaces/{v0.SPACE}", {})], provenance
        )
        await state.commit(
            v0.SPACE,
            [
                StateChange(
                    "surface/entries/e1", item.model_dump(mode="json", exclude={"evidence_count"})
                ),
                StateChange("skeleton/nodes/e1", entry_node(item).model_dump(mode="json")),
                StateChange(f"skeleton/nodes/{DECISION}", decision.model_dump(mode="json")),
                StateChange(
                    records.decision_key(DECISION),
                    records.decision_delta(
                        DECISION,
                        kind=DecisionKind.UPDATE_STATE,
                        rationale="remember",
                        basis=(BasisRef("event", "event-000000"),),
                        trigger="seed",
                    ).value,
                ),
            ],
            provenance,
        )
        before = await explain(state, v0.SPACE, DECISION)

    async with serving(data, no_model) as app:
        state = v0.state_of(app)
        loaded = (await load_entries(state, v0.SPACE))["e1"]
        assert loaded.evidence == ()
        assert loaded.evidence_count == 3
        # The history upgrade itself changes no entry's own shape. Start also gives an open
        # situation the Core's default end (#1279), so the comparison leaves that out.
        assert loaded.until_default
        own = loaded.model_copy(update={"until": None, "until_default": False, "times": item.times})
        assert render_entry(own) == render_entry(item)
        assert len(await evidence_for(state, v0.SPACE, loaded)) == 3
        cold = await state.list(v0.SPACE, prefix=EVIDENCE)
        edges = await state.list(v0.SPACE, prefix=LINKS)
        hot = await state.get(v0.SPACE, "surface/entries/e1")
        assert hot is not None
        assert len({row.version for row in [*cold, *edges]}) == 1, "one commit externalised it"
        assert hot.version >= cold[0].version, "the default end may follow in its own commit"
        assert await explain(state, v0.SPACE, DECISION) == before
        version = await state.version(v0.SPACE)
        marker = await state.get(v0.SPACE, "migrations/core-history-v1")
        assert marker is not None
        assert marker.version == cold[0].version

    scan = AsyncMock(side_effect=AssertionError("migrated spaces must not scan legacy history"))
    monkeypatch.setattr("ppma.core.facade.legacy_deltas", scan)
    async with serving(data, no_model) as app:
        state = v0.state_of(app)
        assert await state.version(v0.SPACE) == version
        assert await state.list(v0.SPACE, prefix=EVIDENCE) == cold
    assert no_model.requests == []
    scan.assert_not_awaited()
