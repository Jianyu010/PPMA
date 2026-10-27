"""Offline acceptance for explicitly enabled Obsidian writes."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, Refused
from ppma_bridge.sdk.clock import ManualClock

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_obsidian import tools
from ppma_obsidian.connector import CAUSE_TABLE, Connector
from ppma_obsidian.manifest import APP, MANIFEST, VERSION, manifest
from ppma_obsidian.scanner import Scanner
from ppma_obsidian.tools import CreateNote, UpdateNote, VaultWriter, register

NOW = datetime(2026, 10, 26, 8, tzinfo=UTC)


def _command(type_: str, payload: dict[str, str]) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="me",
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=NOW,
        expires_at=NOW + timedelta(hours=1),
        confidence=0.9,
        rationale="owner requested the Obsidian write",
        decision_id=new_ulid(),
        payload=payload,
    )


@contextmanager
def _writer_for(
    vault: Path, *, max_note_bytes: int = 1_000_000
) -> Iterator[tuple[AppRuntime, Connector, Scanner]]:
    """Build one write-enabled runtime over a vault and close it afterwards."""
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(
        manifest(allow_writes=True),
        client,
        vault.parent / "data" / "app.db",
        clock=ManualClock(NOW),
    )
    scanner = Scanner(vault, max_note_bytes=max_note_bytes)
    connector = Connector(runtime, [scanner])
    try:
        yield runtime, connector, scanner
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def _observe(connector: Connector) -> None:
    """Run the polls a note needs before the connector reports it as observed."""

    async def poll() -> None:
        await connector.sync_once()
        await connector.sync_once()

    asyncio.run(poll())


def test_writes_are_absent_by_default_and_explicitly_enabled() -> None:
    assert MANIFEST.tools == ()
    assert MANIFEST.display_name == "Obsidian (read-only)"
    enabled = manifest(allow_writes=True)
    assert enabled.display_name == "Obsidian (writes enabled)"
    assert [tool.name for tool in enabled.tools] == [
        "obsidian.create_note",
        "obsidian.update_note",
    ]
    for tool in enabled.tools:
        schema = tool.output_schema
        assert schema is not None
        assert "verified_on_disk" in schema["required"]
        assert "vault_label" in schema["required"]
        assert schema["properties"]["verified_on_disk"]["const"] is True


def test_write_tools_name_the_selected_vaults() -> None:
    """The Commander can only issue a vault id it was told (#1691)."""
    one = manifest(allow_writes=True, vaults=[("a" * 24, "Notes")])
    create, update = one.tools
    for tool in (create, update):
        assert "'Notes' = " + "a" * 24 in tool.description
        assert "vault_id may be omitted" in tool.description
        assert tool.input_schema["properties"]["vault_id"]["enum"] == ["a" * 24]
        assert "vault_id" not in tool.input_schema["required"]
    two = manifest(allow_writes=True, vaults=[("a" * 24, "Notes"), ("b" * 24, "Work")])
    for tool in two.tools:
        assert "Selected vaults (label = vault_id): 'Notes' = " + "a" * 24 in tool.description
        assert tool.input_schema["properties"]["vault_id"]["enum"] == ["a" * 24, "b" * 24]
        assert "vault_id" in tool.input_schema["required"]
    none = manifest(allow_writes=True)
    assert "No vault is selected yet" in none.tools[0].description
    assert "enum" not in none.tools[0].input_schema["properties"]["vault_id"]


def test_create_defaults_to_the_only_vault_and_takes_its_label(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / "PPMA").mkdir(parents=True)
    with _writer_for(vault) as (runtime, connector, scanner):
        writer = register(runtime, connector)
        unnamed = writer.create(CreateNote(path="PPMA/a.md", content="a\n"), "cmd-a")
        assert unnamed["vault_id"] == scanner.vault_id
        assert unnamed["vault_label"] == "vault"
        by_label = writer.create(
            CreateNote(vault_id="Vault", path="PPMA/b.md", content="b\n"), "cmd-b"
        )
        assert by_label["vault_id"] == scanner.vault_id
        with pytest.raises(Refused, match="not selected"):
            writer.create(
                CreateNote(vault_id="elsewhere", path="PPMA/c.md", content="c\n"), "cmd-c"
            )
        assert sorted(p.name for p in (vault / "PPMA").iterdir()) == ["a.md", "b.md"]


def test_a_vault_must_be_named_when_several_are_selected(tmp_path: Path) -> None:
    first = tmp_path / "notes"
    second = tmp_path / "work" / "notes"  # the same label twice: only the id tells them apart
    first.mkdir()
    second.mkdir(parents=True)
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    scanners = [Scanner(first), Scanner(second)]
    runtime = AppRuntime(
        manifest(allow_writes=True, vaults=[(s.vault_id, s.root.name) for s in scanners]),
        client,
        tmp_path / "data" / "app.db",
        clock=ManualClock(NOW),
    )
    try:
        writer = register(runtime, Connector(runtime, scanners))
        with pytest.raises(Refused, match="Several"):
            writer.create(CreateNote(path="a.md", content="a\n"), "cmd-a")
        with pytest.raises(Refused, match="several selected vaults"):
            writer.create(CreateNote(vault_id="notes", path="a.md", content="a\n"), "cmd-b")
        landed = writer.create(
            CreateNote(vault_id=scanners[1].vault_id, path="a.md", content="a\n"), "cmd-c"
        )
        assert landed["vault_id"] == scanners[1].vault_id
        assert (second / "a.md").exists()
        assert not (first / "a.md").exists()
    finally:
        runtime.close()
        asyncio.run(client.aclose())


def test_create_and_update_are_bounded_and_causally_sensed(tmp_path: Path) -> None:
    asyncio.run(_create_and_update_are_bounded_and_causally_sensed(tmp_path))


async def _create_and_update_are_bounded_and_causally_sensed(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    client = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space="me",
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(
        manifest(allow_writes=True),
        client,
        tmp_path / "data" / "app.db",
        clock=ManualClock(NOW),
    )
    scanner = Scanner(vault)
    connector = Connector(runtime, [scanner])
    register(runtime, connector)
    try:
        assert await connector.sync_once() == 0  # an empty vault establishes the baseline
        create = _command(
            "obsidian.create_note",
            {
                "vault_id": scanner.vault_id,
                "path": "PPMA/created.md",
                "content": "# Created by PPMA\n\nFirst version.\n",
            },
        )
        (vault / "PPMA").mkdir()
        await runtime._handle_command(create)
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == (
            "# Created by PPMA\n\nFirst version.\n"
        )
        created_outcome = runtime.recorded_outcome(create.id)
        assert created_outcome is not None
        created_receipt = created_outcome.payload["result"]
        assert created_receipt["verified_on_disk"] is True
        assert created_receipt["vault_label"] == "vault"
        assert created_receipt["path"] == "PPMA/created.md"
        assert created_receipt["vault_id"] == scanner.vault_id
        assert await connector.sync_once() == 0
        assert await connector.sync_once() == 1

        state = connector.states[scanner.vault_id]
        note = state.notes["PPMA/created.md"]
        update = _command(
            "obsidian.update_note",
            {
                "vault_id": scanner.vault_id,
                "note_id": note.note_id,
                "content": "# Created by PPMA\n\nUpdated safely.\n",
            },
        )
        await runtime._handle_command(update)
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == (
            "# Created by PPMA\n\nUpdated safely.\n"
        )
        updated_outcome = runtime.recorded_outcome(update.id)
        assert updated_outcome is not None
        updated_receipt = updated_outcome.payload["result"]
        assert updated_receipt["verified_on_disk"] is True
        assert updated_receipt["vault_label"] == "vault"
        assert updated_receipt["path"] == "PPMA/created.md"
        assert updated_receipt["note_id"] == note.note_id
        assert await connector.sync_once() == 0
        assert await connector.sync_once() == 1

        with runtime.transaction() as conn:
            messages = [json.loads(row[0]) for row in conn.execute("SELECT payload FROM outbox")]
        facts = [message for message in messages if message["type"].startswith("obsidian.")]
        assert [(message["type"], message["causation_id"]) for message in facts] == [
            ("obsidian.note_created", create.id),
            ("obsidian.note_updated", update.id),
        ]

        (vault / "PPMA" / "created.md").write_text("# User edit\n", encoding="utf-8")
        stale = _command(
            "obsidian.update_note",
            {
                "vault_id": scanner.vault_id,
                "note_id": note.note_id,
                "content": "# Must not overwrite the user\n",
            },
        )
        await runtime._handle_command(stale)
        stale_outcome = runtime.recorded_outcome(stale.id)
        assert stale_outcome is not None
        assert stale_outcome.payload["status"] == "rejected"
        assert (vault / "PPMA" / "created.md").read_text(encoding="utf-8") == "# User edit\n"

        traversal = _command(
            "obsidian.create_note",
            {
                "vault_id": scanner.vault_id,
                "path": "../outside.md",
                "content": "must stay inside",
            },
        )
        await runtime._handle_command(traversal)
        outcome = runtime.recorded_outcome(traversal.id)
        assert outcome is not None
        assert outcome.payload["status"] == "rejected"
        assert not (tmp_path / "outside.md").exists()
    finally:
        runtime.close()
        await client.aclose()


def test_a_windows_drive_relative_path_is_refused() -> None:
    """`D:note.md` is drive-relative on Windows and would leave the selected vault (#1521 F1)."""
    for raw in ("D:evil.md", "sub/D:evil.md", "/absolute.md", r"..\escape.md", ".hidden/x.md"):
        with pytest.raises(Refused):
            VaultWriter.relative_path(raw)


def test_create_refuses_a_directory_the_scan_never_indexes(tmp_path: Path) -> None:
    """A note the walk never enters would be reported executed and never sensed (#1521 F3)."""
    vault = tmp_path / "vault"
    (vault / "node_modules").mkdir(parents=True)
    (vault / "drafts").mkdir()
    (vault / ".gitignore").write_text("drafts/\n", encoding="utf-8")
    with _writer_for(vault) as (_runtime, connector, scanner):
        writer = VaultWriter(connector)
        for path in ("node_modules/note.md", "drafts/note.md"):
            with pytest.raises(Refused):
                writer.create(
                    CreateNote(vault_id=scanner.vault_id, path=path, content="x"), "01CMD"
                )
        assert not (vault / "node_modules" / "note.md").exists()
        assert not (vault / "drafts" / "note.md").exists()


def test_create_still_lands_without_hard_link_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """exFAT and some SMB shares lack hard links; O_EXCL keeps it exclusive (#1521 F5)."""
    vault = tmp_path / "vault"
    vault.mkdir()

    def no_links(*_: object) -> None:
        raise OSError("hard links are unsupported")

    monkeypatch.setattr(os, "link", no_links)
    with _writer_for(vault) as (_runtime, connector, scanner):
        writer = VaultWriter(connector)
        result = writer.create(
            CreateNote(vault_id=scanner.vault_id, path="note.md", content="# Note\n"), "01CMD"
        )
        assert (vault / "note.md").read_text(encoding="utf-8") == "# Note\n"
        assert result["path"] == "note.md"


def test_update_refuses_a_note_that_changed_while_the_update_was_prepared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The destination is re-read before the swap, not only before the temp write (#1521 F2)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    with _writer_for(vault) as (_runtime, connector, scanner):
        _observe(connector)
        note = connector.states[scanner.vault_id].notes["note.md"]
        calls = {"count": 0}
        real = tools.read_bounded

        def concurrent_edit(target: Path, limit: int) -> bytes:
            calls["count"] += 1
            raw = real(target, limit)
            return raw + b"# typed by hand\n" if calls["count"] == 2 else raw

        monkeypatch.setattr(tools, "read_bounded", concurrent_edit)
        with pytest.raises(Refused):
            VaultWriter(connector).update(
                UpdateNote(vault_id=scanner.vault_id, note_id=note.note_id, content="# Second\n"),
                "01CMD",
            )
        assert (vault / "note.md").read_text(encoding="utf-8") == "# First\n"


def test_update_refuses_a_note_that_grew_past_the_byte_cap(tmp_path: Path) -> None:
    """An observed note can grow; the write path must not buffer it whole (#1521 F6)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Small\n", encoding="utf-8")
    with _writer_for(vault, max_note_bytes=500) as (_runtime, connector, scanner):
        _observe(connector)
        note = connector.states[scanner.vault_id].notes["note.md"]
        (vault / "note.md").write_text("x" * 4000, encoding="utf-8")
        with pytest.raises(Refused):
            VaultWriter(connector).update(
                UpdateNote(vault_id=scanner.vault_id, note_id=note.note_id, content="# New\n"),
                "01CMD",
            )
        assert (vault / "note.md").read_text(encoding="utf-8") == "x" * 4000


def test_sweep_removes_only_this_connectors_leftover_temps(tmp_path: Path) -> None:
    """A crash can leave a hidden temp; the owner's own dotfiles stay (#1521 F7, F12)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Note\n", encoding="utf-8")
    leftover = vault / f".ppma-{new_ulid()}.tmp"
    leftover.write_text("half written", encoding="utf-8")
    owners = (".keep.md", ".notes.ppma-backup.tmp", ".ppma-not-a-command-id.tmp")
    for name in owners:
        (vault / name).write_text("mine", encoding="utf-8")
    scanner = Scanner(vault)
    assert scanner.sweep_temporary_files() == 1
    assert not leftover.exists()
    for name in owners:
        assert (vault / name).read_text(encoding="utf-8") == "mine"
    assert (vault / "note.md").read_text(encoding="utf-8") == "# Note\n"


def test_a_case_or_dot_alias_cannot_reach_a_skipped_directory(tmp_path: Path) -> None:
    """Windows resolves `NODE_MODULES/` and `Private./` to the real skipped dirs (#1521 F8)."""
    vault = tmp_path / "vault"
    (vault / "node_modules").mkdir(parents=True)
    (vault / "Private").mkdir()
    with _writer_for(vault) as (_runtime, connector, scanner):
        writer = VaultWriter(connector)
        for path in ("NODE_MODULES/note.md", "Private./note.md"):
            with pytest.raises(Refused):
                writer.create(
                    CreateNote(vault_id=scanner.vault_id, path=path, content="x"), new_ulid()
                )
        assert not (vault / "node_modules" / "note.md").exists()
        assert not any((vault / "Private").iterdir())


def test_the_temp_name_is_bounded_by_the_command_not_the_note() -> None:
    """`.<note name>.ppma-….tmp` would overflow the component limit on a long note (#1521 F13)."""
    note = Path("vault") / f"{'n' * 240}.md"
    temp = VaultWriter._temp(note, new_ulid())
    assert temp.parent == note.parent
    assert temp.name.startswith(".ppma-")
    assert temp.name.endswith(".tmp")
    assert len(temp.name) == len(".ppma-") + 26 + len(".tmp")


def test_a_failed_fallback_write_leaves_no_partial_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without hard links a create writes in place; a failure must not leave a stub (#1521 F10)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    real_fsync = os.fsync
    calls = {"count": 0}

    def no_links(*_: object) -> None:
        raise OSError("hard links are unsupported")

    def fail_the_second_fsync(descriptor: int) -> None:
        calls["count"] += 1
        if calls["count"] == 2:  # the temp write fsyncs first, the in-place target second
            raise OSError("no space left on device")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(os, "fsync", fail_the_second_fsync)
    with _writer_for(vault) as (_runtime, connector, scanner):
        with pytest.raises(Refused):
            VaultWriter(connector).create(
                CreateNote(vault_id=scanner.vault_id, path="note.md", content="# Note\n"),
                new_ulid(),
            )
        assert not (vault / "note.md").exists()
        assert list(vault.iterdir()) == []


def test_an_identical_content_write_does_not_keep_its_cause_row(tmp_path: Path) -> None:
    """A write the scan cannot see change emits no event, so its row must not linger (#1521 F4)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Same\n", encoding="utf-8")
    with _writer_for(vault) as (_runtime, connector, scanner):
        asyncio.run(_identical_content_write(connector, scanner))


async def _identical_content_write(connector: Connector, scanner: Scanner) -> None:
    await connector.sync_once()
    await connector.sync_once()
    note = connector.states[scanner.vault_id].notes["note.md"]
    VaultWriter(connector).update(
        UpdateNote(vault_id=scanner.vault_id, note_id=note.note_id, content="# Same\n"), new_ulid()
    )
    await connector.sync_once()
    await connector.sync_once()
    with connector.runtime.transaction() as conn:
        left = conn.execute(f"SELECT COUNT(*) FROM {CAUSE_TABLE}").fetchone()
    assert left is not None
    assert left[0] == 0


def test_a_write_never_sensed_does_not_strand_its_cause_row(tmp_path: Path) -> None:
    """A row whose content can no longer appear is pruned by the next committing scan (#1521 F4)."""
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# First\n", encoding="utf-8")
    with _writer_for(vault) as (runtime, connector, scanner):
        asyncio.run(_stranded_cause_row(runtime, connector, scanner, vault))


async def _stranded_cause_row(
    runtime: AppRuntime, connector: Connector, scanner: Scanner, vault: Path
) -> None:
    await connector.sync_once()
    with runtime.transaction() as conn:
        conn.execute(
            f"INSERT INTO {CAUSE_TABLE} (vault_id, path, content_hash, command_id) "
            "VALUES (?, ?, ?, ?)",
            (scanner.vault_id, "note.md", "0" * 64, "01CMD"),
        )
    (vault / "note.md").write_text("# Second\n", encoding="utf-8")
    await connector.sync_once()
    await connector.sync_once()
    with runtime.transaction() as conn:
        left = conn.execute(
            f"SELECT COUNT(*) FROM {CAUSE_TABLE} WHERE command_id = ?", ("01CMD",)
        ).fetchone()
    assert left is not None
    assert left[0] == 0


def test_create_readback_mismatch_never_reports_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note may have landed; do not return a false receipt or erase it."""
    vault = tmp_path / "vault"
    vault.mkdir()
    with _writer_for(vault) as (_runtime, connector, scanner):
        monkeypatch.setattr(tools, "read_bounded", lambda _target, _cap: b"wrong bytes")
        with pytest.raises(Refused, match="read-back did not match"):
            VaultWriter(connector).create(
                CreateNote(vault_id=scanner.vault_id, path="note.md", content="# Intended\n"),
                new_ulid(),
            )
        assert (vault / "note.md").read_text(encoding="utf-8") == "# Intended\n"


def test_create_unreadable_after_commit_is_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()

    def unreadable(_target: Path, _cap: int) -> bytes:
        raise OSError("read permission changed")

    with _writer_for(vault) as (_runtime, connector, scanner):
        monkeypatch.setattr(tools, "read_bounded", unreadable)
        with pytest.raises(Refused, match="could not verify"):
            VaultWriter(connector).create(
                CreateNote(vault_id=scanner.vault_id, path="note.md", content="# Intended\n"),
                new_ulid(),
            )
        assert (vault / "note.md").exists()


def test_update_readback_mismatch_never_reports_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "note.md").write_text("# Before\n", encoding="utf-8")
    with _writer_for(vault) as (_runtime, connector, scanner):
        _observe(connector)
        note = connector.states[scanner.vault_id].notes["note.md"]
        original = tools.read_bounded
        reads = 0

        def change_after_replace(target: Path, cap: int) -> bytes:
            nonlocal reads
            reads += 1
            data = original(target, cap)
            return b"wrong bytes" if reads == 3 else data

        monkeypatch.setattr(tools, "read_bounded", change_after_replace)
        with pytest.raises(Refused, match="read-back did not match"):
            VaultWriter(connector).update(
                UpdateNote(vault_id=scanner.vault_id, note_id=note.note_id, content="# After\n"),
                new_ulid(),
            )
        assert (vault / "note.md").read_text(encoding="utf-8") == "# After\n"
