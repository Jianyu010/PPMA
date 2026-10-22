"""The owner's readable export of one space: a versioned zip of JSON and files (#462, ADR-0035).

``ppma export`` and ``GET /_local/export`` both write it through :class:`Exporter`; the layout is
``docs/specs/export-format.md`` (``EXPORT_VERSION``). It reads, through the read ports only:

1. the space's state in one ``list`` (one snapshot; retried until the space version did not move
   under it), sorted into entries, the skeleton, decisions, commands and the rest;
2. the ledger up to the head read *after* the state, so every event the state names is in it;
3. the stored files the ledger's events name (``files://sha256/<hex>``).

The zip is plaintext: it is the owner's copy to read and take elsewhere. Token hashes
(``credentials/``) are left out; they open nothing outside this install.
"""

import asyncio
import json
import re
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Any

from ppma.core.commit import PPMA_VERSION
from ppma.core.history import inline_history
from ppma.core.ingestor.surfaces import open_work_of
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import split
from ppma.core.views import ENTRIES_PREFIX, Views
from ppma.storage.ports.read import (
    EventLedgerReader,
    FileReader,
    LedgerEntry,
    StateReader,
    StateRecord,
)

EXPORT_VERSION = 1
"""The layout's version (``manifest.json``'s ``export_version``); bump it on any change a reader
could notice, and say what changed in ``docs/specs/export-format.md``."""

FORMAT_DOC = "docs/specs/export-format.md"

PLAINTEXT_NOTICE = (
    "This export is not encrypted: it holds everything PPMA keeps about you in plain text. "
    "Keep it somewhere only you can read."
)

_PAGE = 1000
_SNAPSHOT_TRIES = 10
_FILE_URI = re.compile(r"^files://sha256/([0-9a-f]{64})$")

_GROUPS: tuple[tuple[str, str], ...] = (
    (ENTRIES_PREFIX, "memory/entries.jsonl"),
    ("skeleton/nodes/", "skeleton/nodes.jsonl"),
    ("decisions/", "decisions.jsonl"),
)
_COMMANDS = "commands/"
_LEFT_OUT = ("credentials/",)

_README = """PPMA export
===========

{notice}

Space: {space}
Exported: {exported_at}
Format: export_version {version}, described in {doc} of the PPMA repository.

manifest.json             what is in this zip, with counts
surfaces/about_me.json    the external surface, as the app's "About me" shows it
surfaces/internal.json    the internal surface: active entries below the threshold
memory/entries.jsonl      every entry, retired ones too, with its evidence
skeleton/nodes.jsonl      the permanent record: one node per event, entry, decision, command, ...
decisions.jsonl           every decision with its rationale and basis
commands.jsonl            every command PPMA issued, with the outcomes its app reported
state/other.jsonl         the rest of PPMA's state (work, plans, imports, flow policy, ...)
ledger/events.jsonl       every event PPMA recorded, in order
files/index.json          the imported files; their bytes are in files/sha256/<hex>
"""


@dataclass(frozen=True, slots=True)
class Snapshot:
    """What one export read: the space's records at one version and its ledger up to a head."""

    version: int
    records: Sequence[StateRecord]
    events: Sequence[LedgerEntry]


def _jsonl(rows: Sequence[Any]) -> bytes:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")


def _json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _record(record: StateRecord) -> dict[str, Any]:
    provenance = record.provenance
    return {
        "key": record.key,
        "version": record.version,
        "updated_at": record.updated_at.isoformat(),
        "provenance": {
            "actor": provenance.actor,
            "trigger": provenance.trigger,
            "decision_id": provenance.decision_id,
            "basis": list(provenance.basis),
            "at": provenance.at.isoformat(),
        },
        "value": dict(record.value),
    }


def _event(entry: LedgerEntry) -> dict[str, Any]:
    return {
        "seq": entry.seq,
        "recorded_at": entry.recorded_at.isoformat(),
        "message": entry.message.model_dump(mode="json"),
    }


def file_ids(events: Sequence[LedgerEntry]) -> dict[str, list[str]]:
    """Stored files the events name (``files://sha256/<hex>``): digest → ids of the events."""
    named: dict[str, list[str]] = {}
    for entry in events:
        for resource in entry.message.resources:
            match = _FILE_URI.match(resource.uri)
            if match is not None:
                ids = named.setdefault(match.group(1), [])
                if entry.message.id not in ids:
                    ids.append(entry.message.id)
    return named


class Exporter:
    """Writes one space's export zip from the read ports (see the module docstring)."""

    def __init__(
        self,
        state: StateReader,
        ledger: EventLedgerReader,
        files: FileReader,
        views: Views,
        *,
        clock: Callable[[], datetime],
    ) -> None:
        self._state = state
        self._ledger = ledger
        self._files = files
        self._views = views
        self._clock = clock

    async def snapshot(self, space: str) -> Snapshot:
        """The space's records at one version, then its ledger up to the head after them."""
        version = await self._state.version(space)
        records = await self._state.list(space)
        for _ in range(_SNAPSHOT_TRIES):
            after = await self._state.version(space)
            if after == version:
                break
            # A commit landed between the reads: read again, so the version names the records.
            version = after
            records = await self._state.list(space)
        else:
            version = max((record.version for record in records), default=0)
        head = await self._ledger.head(space)
        events: list[LedgerEntry] = []
        while head > (events[-1].seq if events else 0):
            page = await self._ledger.read(
                space, after=events[-1].seq if events else 0, limit=_PAGE
            )
            reached = [entry for entry in page if entry.seq <= head]
            if not reached:
                break  # no progress up to head: stop rather than read the same page again
            events.extend(reached)
        return Snapshot(version=version, records=records, events=events)

    async def write(self, space: str, out: IO[bytes]) -> dict[str, Any]:
        """Write ``space``'s export to ``out`` (a binary file, seekable or not); the manifest."""
        exported_at = self._clock()
        snapshot = await self.snapshot(space)
        thresholds = await self._views.thresholds()

        grouped: dict[str, list[dict[str, Any]]] = {name: [] for _, name in _GROUPS}
        commands: list[StateRecord] = []
        other: list[dict[str, Any]] = []
        entries: list[Entry] = []
        left_out = 0
        for record in inline_history(snapshot.records):
            if record.key.startswith(_LEFT_OUT):
                left_out += 1
                continue
            if record.key.startswith(_COMMANDS):
                commands.append(record)
                continue
            for prefix, name in _GROUPS:
                if record.key.startswith(prefix):
                    grouped[name].append(_record(record))
                    if prefix == ENTRIES_PREFIX:
                        entries.append(Entry.model_validate(record.value))
                    break
            else:
                other.append(_record(record))

        outcomes: dict[str, list[dict[str, Any]]] = {}
        for entry in snapshot.events:
            message = entry.message
            if message.type == "command.outcome" and message.causation_id is not None:
                outcomes.setdefault(message.causation_id, []).append(_event(entry))
        command_rows = [
            {**_record(record), "outcomes": outcomes.get(record.key.removeprefix(_COMMANDS), [])}
            for record in commands
        ]

        # Open work keeps an otherwise bare hold on the surface, as for the Core (#1112 F9).
        external, internal = split(entries, thresholds, open_work_of(snapshot.records))
        about_me = self._views.about_me(external, snapshot.version).model_dump(mode="json")
        internal_statements = [
            statement.model_dump(mode="json") for statement in self._views.statements(internal)
        ]
        internal_view = {
            "surface": "internal",
            "version": snapshot.version,
            "statements": internal_statements,
        }

        def serialised() -> dict[str, bytes]:
            return {
                "surfaces/about_me.json": _json(about_me),
                "surfaces/internal.json": _json(internal_view),
                **{name: _jsonl(rows) for name, rows in grouped.items()},
                "commands.jsonl": _jsonl(command_rows),
                "state/other.jsonl": _jsonl(other),
                "ledger/events.jsonl": _jsonl([_event(entry) for entry in snapshot.events]),
            }

        # The JSON of a real space is large: build it in a worker thread, off the server's loop.
        members = await asyncio.to_thread(serialised)
        counts = {
            "about_me": len(about_me["statements"]),
            "internal": len(internal_statements),
            "entries": len(grouped["memory/entries.jsonl"]),
            "retired_entries": sum(not entry.active for entry in entries),
            "skeleton_nodes": len(grouped["skeleton/nodes.jsonl"]),
            "decisions": len(grouped["decisions.jsonl"]),
            "commands": len(command_rows),
            "other_state": len(other),
            "events": len(snapshot.events),
        }

        stamp = exported_at.timetuple()[:6]
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:

            async def put(name: str, data: bytes) -> None:
                info = zipfile.ZipInfo(name, date_time=stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                await asyncio.to_thread(archive.writestr, info, data)

            index: list[dict[str, Any]] = []
            for digest, event_ids in file_ids(snapshot.events).items():
                ref = await self._files.stat(space, digest)
                if ref is None:
                    index.append({"sha256": digest, "events": event_ids, "missing": True})
                    continue
                path = f"files/sha256/{digest}"
                await put(path, await self._files.read(space, digest))
                index.append(
                    {
                        "sha256": digest,
                        "path": path,
                        "mime_type": ref.mime_type,
                        "size": ref.size,
                        "created_at": ref.created_at.isoformat(),
                        "origin_uri": ref.origin_uri,
                        "events": event_ids,
                        "missing": False,
                    }
                )
            members["files/index.json"] = await asyncio.to_thread(_json, index)
            counts["files"] = sum(not item["missing"] for item in index)
            counts["missing_files"] = sum(bool(item["missing"]) for item in index)

            manifest = {
                "export_version": EXPORT_VERSION,
                "format": FORMAT_DOC,
                "plaintext": True,
                "notice": PLAINTEXT_NOTICE,
                "ppma_version": PPMA_VERSION,
                "space": space,
                "exported_at": exported_at.isoformat(),
                "state_version": snapshot.version,
                "ledger_head": snapshot.events[-1].seq if snapshot.events else 0,
                "left_out": {"credentials": left_out},
                "counts": counts,
                "members": sorted(
                    [*members, "manifest.json", "README.txt"]
                    + [str(item["path"]) for item in index if not item["missing"]]
                ),
            }
            readme = _README.format(
                notice=PLAINTEXT_NOTICE,
                space=space,
                exported_at=manifest["exported_at"],
                version=EXPORT_VERSION,
                doc=FORMAT_DOC,
            )
            await put("manifest.json", _json(manifest))
            await put("README.txt", readme.encode("utf-8"))
            for name, data in members.items():
                await put(name, data)
        return manifest
