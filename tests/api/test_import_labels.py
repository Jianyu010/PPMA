"""Owner-scoped import labels through real SQLite intake, command flow and restart (#449)."""

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from ppma.core.flow.check import holds
from ppma.core.flow.labels import Labeller, flow_of
from ppma.core.flow.state import FlowState
from ppma.core.ingestor.surfaces import load_entries
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.standard import IMPORT_ITEM
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.api.test_flow_policy import _manifest
from tests.api.test_imports import NoModel, _multipart, _one_record_per_event, serving

SPACE = "me"


def _book(request: AskRequest) -> dict[str, Any]:
    entries = v0.surface_entries(request)
    if not entries:
        return v0.SILENT_DECIDE
    return v0.decide(
        [
            {
                "target": "calendar",
                "type": "calendar.add_block",
                "args": {"title": "Imported note"},
                "about": [entries[0]["id"]],
                "confidence": 0.9,
                "reason": "act on the imported note",
            }
        ]
    )


async def _upload(app: FastAPI, label: str | None, *, name: str = "note.txt") -> helpers.Response:
    body, media = _multipart([(name, "text/plain", b"A public timetable")])
    path = "/_local/imports" + (f"?sensitivity={label}" if label is not None else "")
    return await helpers.request(
        app, "POST", path, headers={**helpers.AUTH, "content-type": media}, body=body
    )


@pytest.mark.anyio
@pytest.mark.parametrize("label", [None, "health", "financial", "personal", "general"])
async def test_only_general_imports_reach_a_general_only_engine_and_uncleared_calendar(
    tmp_path: Path, label: str | None
) -> None:
    inner = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": _book}, clock=v0.utcnow
    )
    guarded = ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD))
    async with serving(tmp_path / "data", guarded) as app:
        await v0.register(app, _manifest("calendar", "calendar.block_added", "general"))
        response = await _upload(app, label)
        assert response.status == 202, response.body
        assert response.json()["sensitivity"] == label
        assert await app.state.runtime.settle(10)
        entries = await load_entries(v0.state_of(app), SPACE)
        commands = [
            m for m in await v0.ledger_messages(app, SPACE) if m.type == "calendar.add_block"
        ]
        if label == "general":
            assert entries
            assert commands
            assert all(request.sensitivity == frozenset({"general"}) for request in inner.requests)
            assert all(
                source.owner_label == "general"
                for e in entries.values()
                for source in e.shaped_by or ()
            )
            assert await v0.state_of(app).list(SPACE, prefix="flow/clearances/") == []
        else:
            assert entries == {}
            assert commands == []
            assert all(not r.attachments and not r.sensitivity for r in inner.requests)
        jobs = await helpers.request(app, "GET", "/_local/imports", headers=helpers.AUTH)
        assert jobs.json()[0]["sensitivity"] == label
        pins = await v0.state_of(app).list(SPACE, prefix="owner_import_labels/")
        assert len(pins) == (0 if label is None else 1)


@pytest.mark.anyio
async def test_labels_survive_restart_and_reimport_without_reclassifying_other_files(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    agent = FakeAgent(
        {"ingest.batch_extract": _one_record_per_event, "command.decide": v0.SILENT_DECIDE},
        clock=v0.utcnow,
    )
    async with serving(data, agent) as app:
        first = (await _upload(app, "general")).json()["import_id"]
        assert await app.state.runtime.settle(10)
        await _upload(app, "health", name="health.txt")
        assert await app.state.runtime.settle(10)
        items = [m for m in await v0.ledger_messages(app, SPACE) if m.type == IMPORT_ITEM]
        assert len(items) == 2
        assert not any("sensitivity" in message.payload for message in items)
        pins_before = await v0.state_of(app).list(SPACE, prefix="owner_import_labels/")
    no_model = NoModel()
    async with serving(data, no_model) as app:
        assert await v0.state_of(app).list(SPACE, prefix="owner_import_labels/") == pins_before
        entries = await load_entries(v0.state_of(app), SPACE)
        labeller = Labeller({}, {})
        labels = {next(iter(labeller.sensitivity(e.shaped_by or ()))) for e in entries.values()}
        assert labels == {"general", "health"}
        health = next(
            e for e in entries.values() if any(s.owner_label == "health" for s in e.shaped_by or ())
        )
        assert holds("calendar", flow_of(labeller, entries, bound=[health.entry_id]), FlowState())
        assert no_model.requests == []
    async with serving(data, agent) as app:
        response = await helpers.request(
            app, "POST", f"/_local/imports/{first}/again", headers=helpers.AUTH
        )
        assert response.status == 202, response.body
        assert response.json()["sensitivity"] == "general"
        assert await app.state.runtime.settle(10)
        pins = await v0.state_of(app).list(SPACE, prefix="owner_import_labels/")
        assert len(pins) == 3
        general = [row for row in pins if row.value["sensitivity"] == "general"]
        assert len(general) == 2
        assert set(general[0].value["events"]).isdisjoint(general[1].value["events"])


@pytest.mark.anyio
async def test_invalid_label_is_rejected_before_files_or_events_are_kept(tmp_path: Path) -> None:
    async with serving(tmp_path / "data", FakeAgent()) as app:
        response = await _upload(app, "public")
        assert response.status == 422
        assert await v0.ledger_messages(app, SPACE) == []
        assert await v0.state_of(app).list(SPACE, prefix="owner_import_labels/") == []
        assert not any(path.is_file() for path in (tmp_path / "data" / "files").rglob("*"))


@pytest.mark.anyio
async def test_app_credentials_cannot_choose_owner_import_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.api.imports import MANIFEST
    from ppma.bootstrap import build

    monkeypatch.setenv("PPMA_OWNER_TOKEN", "owner-for-label-test-" + "x" * 32)
    app = build("default", data_dir=tmp_path / "strict", agent_instance=FakeAgent(), auth="strict")
    async with app.router.lifespan_context(app):
        await app.state.core.register_manifest(MANIFEST)
        issued = await app.state.core.issue_app_token("files", revoke_previous=False)
        body, media = _multipart([("private.txt", "text/plain", b"private")])
        response = await helpers.request(
            app,
            "POST",
            "/_local/imports?sensitivity=general",
            headers={"authorization": f"Bearer {issued.token}", "content-type": media},
            body=body,
        )
        assert response.status == 403
        assert await v0.state_of(app).list(SPACE, prefix="owner_import_labels/") == []
        assert await v0.ledger_messages(app, SPACE) == []


@pytest.mark.anyio
async def test_the_kept_label_is_immutable_and_audited_as_an_owner_decision(tmp_path: Path) -> None:
    from ppma_contracts.flow import Sensitivity

    async with serving(tmp_path / "data", FakeAgent()) as app:
        await _upload(app, "general")
        assert await app.state.runtime.settle(10)
        state = v0.state_of(app)
        pins = await state.list(SPACE, prefix="owner_import_labels/")
        items = [
            message
            for message in await v0.ledger_messages(app, SPACE)
            if message.type == IMPORT_ITEM
        ]
        with pytest.raises(ValueError, match="cannot be replaced"):
            await app.state.core.label_import(SPACE, items, Sensitivity.HEALTH)
        assert await state.list(SPACE, prefix="owner_import_labels/") == pins
        decision = await state.get(SPACE, f"decisions/{pins[0].provenance.decision_id}")
        assert decision is not None
        assert "owner" in decision.value["rationale"]
        assert "general" in decision.value["rationale"]
