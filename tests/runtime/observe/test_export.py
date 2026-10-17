"""The export zip's layout and manifest, over in-memory stores (#462, ADR-0035).

A small space is seeded through the stores directly: an entry on each surface, a retired one, a
decision, a command and its outcome, a skeleton node, a token hash and an imported file. The
zip holds each where ``docs/specs/export-format.md`` says, and nothing else.
"""

import asyncio
import io
import json
import zipfile
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import Claim, Entry, Evidence, Lifecycle, Origin, Tier, Times
from ppma.core.views import Views
from ppma.runtime.observe.export import EXPORT_VERSION, PLAINTEXT_NOTICE, Exporter
from ppma.storage.adapters.memory import (
    InMemoryEventLedger,
    InMemoryFileStore,
    InMemoryStateStore,
)
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.ids import new_ulid

SPACE = "me"
NOW = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)
PDF = b"%PDF-1.7\n%%EOF\n"
MEMBERS = {
    "manifest.json",
    "README.txt",
    "surfaces/about_me.json",
    "surfaces/internal.json",
    "memory/entries.jsonl",
    "skeleton/nodes.jsonl",
    "decisions.jsonl",
    "commands.jsonl",
    "state/other.jsonl",
    "ledger/events.jsonl",
    "files/index.json",
}


def _entry(entry_id: str, text: str, confidence: float, *, retired: bool = False) -> Entry:
    return Entry(
        entry_id=entry_id,
        category="fact",
        claim=Claim(text=text),
        origin=Origin.EXTRACTED,
        confidence=confidence,
        tier=Tier.PROFILE,
        lifecycle=Lifecycle(state="retired" if retired else "active"),
        times=Times(first_seen=NOW, last_seen=NOW, last_changed=NOW),
        evidence=(Evidence(event_id="e1", at=NOW, summary=f"said: {text}"),),
    )


def _message(type_: str, *, causation_id: str | None = None, **fields: Any) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=SPACE,
        source=Source(app="notes", app_version="1"),
        occurred_at=NOW,
        causation_id=causation_id,
        **fields,
    )


async def _seeded() -> tuple[Exporter, dict[str, Any]]:
    state = InMemoryStateStore(clock=lambda: NOW)
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    files = InMemoryFileStore(clock=lambda: NOW)
    stored = await files.put(SPACE, PDF, mime_type="application/pdf")
    uri = f"files://sha256/{stored.file_id}"
    item = _message("import.item", resources=[ResourceRef(uri=uri, mime_type="application/pdf")])
    other = _message("notes.page_saved", resources=[ResourceRef(uri="notes://page/1")])
    command_id = new_ulid()
    outcome = _message(
        "command.outcome",
        causation_id=command_id,
        payload={"status": "executed", "path": "auto"},
    )
    for message in (item, other, outcome):
        await ledger.append(SPACE, message)
    seen = _entry("E-seen", "runs on Tuesdays", 0.9)
    quiet = _entry("E-quiet", "may like tennis", 0.2)
    gone = _entry("E-gone", "lives in Paris", 0.9, retired=True)
    changes = [
        *(
            StateChange(f"surface/entries/{entry.entry_id}", entry.model_dump(mode="json"))
            for entry in (seen, quiet, gone)
        ),
        StateChange("skeleton/nodes/N1", {"node_id": "N1", "kind": "event", "summary": "x"}),
        StateChange("decisions/D1", {"kind": "noop", "rationale": "nothing due", "basis": []}),
        StateChange(f"commands/{command_id}", {"command_id": command_id, "type": "ui.notify"}),
        StateChange("surface/work/W1", {"kind": "command", "id": command_id}),
        StateChange("credentials/tokens/notes", {"hash": "secret-ish"}),
    ]
    provenance = CommitProvenance(
        actor="test", trigger="seed", decision_id=None, basis=("seed",), at=NOW
    )
    await state.commit(SPACE, changes, provenance)
    exporter = Exporter(
        state, ledger, files, Views(state, PluginRegistry(state)), clock=lambda: NOW
    )
    return exporter, {"file_id": stored.file_id, "command_id": command_id, "item": item.id}


def _lines(archive: zipfile.ZipFile, name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in archive.read(name).decode("utf-8").splitlines()]


@pytest.mark.anyio
async def test_the_zip_has_the_documented_layout_and_manifest() -> None:
    exporter, seeded = await _seeded()
    out = io.BytesIO()
    manifest = await exporter.write(SPACE, out)
    archive = zipfile.ZipFile(io.BytesIO(out.getvalue()))
    file_member = f"files/sha256/{seeded['file_id']}"
    assert set(archive.namelist()) == MEMBERS | {file_member}

    assert json.loads(archive.read("manifest.json")) == manifest
    assert manifest["export_version"] == EXPORT_VERSION
    assert manifest["format"] == "docs/specs/export-format.md"
    assert manifest["plaintext"] is True
    assert manifest["notice"] == PLAINTEXT_NOTICE
    assert manifest["space"] == SPACE
    assert manifest["exported_at"] == NOW.isoformat()
    assert manifest["state_version"] == 1
    assert manifest["ledger_head"] == 3
    assert manifest["left_out"] == {"credentials": 1}
    assert set(manifest["members"]) == set(archive.namelist())
    assert manifest["counts"] == {
        "about_me": 1,
        "internal": 1,
        "entries": 3,
        "retired_entries": 1,
        "skeleton_nodes": 1,
        "decisions": 1,
        "commands": 1,
        "other_state": 1,
        "events": 3,
        "files": 1,
        "missing_files": 0,
    }
    assert PLAINTEXT_NOTICE in archive.read("README.txt").decode("utf-8")


@pytest.mark.anyio
async def test_each_part_lands_in_its_file() -> None:
    exporter, seeded = await _seeded()
    out = io.BytesIO()
    await exporter.write(SPACE, out)
    archive = zipfile.ZipFile(out)

    about_me = json.loads(archive.read("surfaces/about_me.json"))
    assert about_me["view"] == "about_me"
    assert [s["text"] for s in about_me["statements"]] == ["runs on Tuesdays"]
    internal = json.loads(archive.read("surfaces/internal.json"))
    assert [s["text"] for s in internal["statements"]] == ["may like tennis"]

    entries = {row["value"]["entry_id"]: row for row in _lines(archive, "memory/entries.jsonl")}
    assert set(entries) == {"E-seen", "E-quiet", "E-gone"}
    assert entries["E-gone"]["value"]["lifecycle"]["state"] == "retired"
    assert entries["E-seen"]["value"]["evidence"][0]["summary"] == "said: runs on Tuesdays"
    assert entries["E-seen"]["provenance"]["actor"] == "test"

    assert _lines(archive, "decisions.jsonl")[0]["value"]["rationale"] == "nothing due"
    assert _lines(archive, "skeleton/nodes.jsonl")[0]["value"]["summary"] == "x"
    (command,) = _lines(archive, "commands.jsonl")
    assert command["value"]["command_id"] == seeded["command_id"]
    assert [o["message"]["payload"]["status"] for o in command["outcomes"]] == ["executed"]
    assert [row["key"] for row in _lines(archive, "state/other.jsonl")] == ["surface/work/W1"]
    assert "credentials" not in archive.read("state/other.jsonl").decode("utf-8")

    events = _lines(archive, "ledger/events.jsonl")
    assert [event["seq"] for event in events] == [1, 2, 3]
    (index,) = json.loads(archive.read("files/index.json"))
    assert index["sha256"] == seeded["file_id"]
    assert index["mime_type"] == "application/pdf"
    assert index["events"] == [seeded["item"]]
    assert archive.read(index["path"]) == PDF


@pytest.mark.anyio
async def test_an_empty_space_exports_an_empty_zip_with_its_manifest() -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    exporter = Exporter(
        state,
        InMemoryEventLedger(clock=lambda: NOW),
        InMemoryFileStore(clock=lambda: NOW),
        Views(state, PluginRegistry(state)),
        clock=lambda: NOW,
    )
    out = io.BytesIO()
    manifest = await exporter.write("nobody", out)
    assert set(zipfile.ZipFile(out).namelist()) == MEMBERS
    assert manifest["counts"]["entries"] == manifest["counts"]["events"] == 0
    assert manifest["ledger_head"] == manifest["state_version"] == 0


class _RacingLedger(InMemoryEventLedger):
    """Appends an event before the first page is read: a commit racing the export's head."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.reads = 0

    async def read(self, space: str, *, after: int = 0, limit: int = 100) -> Any:
        self.reads += 1
        if self.reads == 1:
            await self.append(space, _message("notes.page_saved"))
        return await super().read(space, after=after, limit=limit)


@pytest.mark.anyio
@pytest.mark.parametrize("seeded", [0, 2])
async def test_events_recorded_after_the_head_end_the_ledger_read(seeded: int) -> None:
    state = InMemoryStateStore(clock=lambda: NOW)
    ledger = _RacingLedger()
    for _ in range(seeded):
        await ledger.append(SPACE, _message("notes.page_saved"))
    exporter = Exporter(
        state,
        ledger,
        InMemoryFileStore(clock=lambda: NOW),
        Views(state, PluginRegistry(state)),
        clock=lambda: NOW,
    )
    snapshot = await asyncio.wait_for(exporter.snapshot(SPACE), timeout=5)
    assert [entry.seq for entry in snapshot.events] == list(range(1, seeded + 1))
