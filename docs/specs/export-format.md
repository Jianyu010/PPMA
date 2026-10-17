# PPMA export format (`export_version` 1)

- Status: implemented (#462)
- Decision: ADR-0035 point 1 (personal data at rest: backup and export first)
- Code: `src/ppma/runtime/observe/export.py` (`Exporter`, `EXPORT_VERSION`),
  `src/ppma/bootstrap/export.py` (`ppma export`), `src/ppma/api/local.py` (`GET /_local/export`)

An export is the owner's readable copy of one space: everything PPMA holds about it, as a zip of
JSON and files, for the owner to read and to take elsewhere. It is **plaintext** (not
encrypted); the command and the zip's `README.txt` say so. It is not a backup: `ppma restore`
does not read it (ADR-0035 point 2). A later import, or another tool, reads it by this document.

## 1. Making one

| Way | Notes |
|---|---|
| `ppma export <path> [--space me] [--data-dir DIR] [--force]` | Reads the data directory (default `~/.local/share/ppma`) directly, through the read ports; takes no lock and writes nothing there, so it works while `ppma serve` runs. Refuses an existing `<path>` unless `--force`; writes the zip `0600` through a temporary file beside it, so a failed export leaves no file. Exit 1, with the reason on stderr, when the directory holds no PPMA database, the database cannot be read, the target is a directory, or the file cannot be written. |
| `GET /_local/export?space=me` | Loopback clients only and the owner only (ADR-0030; any bearer under `--auth dev`), like every `/_local` route. `200 application/zip`, `Content-Disposition: attachment; filename="ppma-export-<UTC stamp>.zip"`, `Cache-Control: no-store`, `X-PPMA-Export-Version`. Served on both profiles; on `fake` it exports the in-memory state. |

The space defaults to `me`, the PPMA app's space. An unknown space exports an empty zip (every
member present, no rows).

### Consistency

The export reads, in this order:

1. the space's state in **one** `StateReader.list` call (one snapshot), with the space version
   read before and after it; if a commit landed in between, the list is read again until the
   version holds still (after ten tries, `state_version` is the highest record version seen);
2. the ledger up to the head read **after** the state: the ledger is appended before the state
   that refers to it is committed, so every event the state names is in the export (events
   recorded after the state snapshot may be too; they are simply not processed yet);
3. the stored files the exported events name.

## 2. Layout

```text
manifest.json             what the zip holds (§3)
README.txt                a plain-words note: plaintext, and what each file is
surfaces/about_me.json    the external surface
surfaces/internal.json    the internal surface
memory/entries.jsonl      every entry, retired ones too, with its evidence
skeleton/nodes.jsonl      the skeleton (the permanent record) with its summaries
decisions.jsonl           every decision, with rationale and basis
commands.jsonl            every command PPMA issued, with the outcomes reported for it
state/other.jsonl         every other state record of the space
ledger/events.jsonl       every recorded event, in ledger order
files/index.json          the imported files the events name
files/sha256/<hex>        each file's bytes (absent for a file the store no longer holds)
```

Text is UTF-8. `.json` files are one indented JSON value; `.jsonl` files hold one JSON object per
line, in key order (state) or `seq` order (ledger). Timestamps are ISO 8601 with a UTC offset.

### State rows

`memory/entries.jsonl`, `skeleton/nodes.jsonl`, `decisions.jsonl`, `commands.jsonl` and
`state/other.jsonl` hold state records, each one row:

```json
{"key": "surface/entries/<id>", "version": 12, "updated_at": "…",
 "provenance": {"actor": "…", "trigger": "…", "decision_id": "…|null", "basis": ["…"], "at": "…"},
 "value": { … }}
```

`value` is the record as PPMA stores it: for an entry, the `Entry` of spec
`epistemic-core-v0.md` §4 (claim, category, origin, confidence, tier, `until`, links, lifecycle,
times, `evidence`, `unplaced`, `shaped_by`); for a skeleton node, its kind, `summary`, time,
links and refs (§11); for a decision, its kind, `rationale` and `basis`; for a command, its type,
target, arguments, confidence and the decision that issued it. A **commands** row adds
`outcomes`: every `command.outcome` event whose `causation_id` is the command's id, as ledger rows
(below), oldest first.

Records are sorted into the files by key prefix: `surface/entries/` → entries, `skeleton/nodes/`
→ skeleton, `decisions/` → decisions, `commands/` → commands, anything else (open work, plans,
wake records, timers, dispatches with their envelopes, import sessions, flow pins, calibration
labels, …) → `state/other.jsonl`. **Left out:** `credentials/` (app token hashes; they open nothing
outside this install); their count is in the manifest's `left_out`.

### Surfaces

`surfaces/about_me.json` is the north contract's `MemoryView` for `about_me`
(`docs/contract.md`): the active entries at or above their category's surface threshold, as the
PPMA app shows them (`id`, `text`, `confidence`, `origin`, `editable`, `updated_at`), oldest change
first; `version` is the export's `state_version`. `surfaces/internal.json` is
`{"surface": "internal", "version", "statements"}` with the same statement shape for the active
entries below their threshold. Retired entries are on neither surface; they are in
`memory/entries.jsonl` with `lifecycle.state: "retired"`.

### Ledger rows

```json
{"seq": 1, "recorded_at": "…", "message": { … the contract Message, verbatim … }}
```

`seq` is the per-space ledger sequence (from 1, gapless). Inline `data:` resources stay inline.

### Files

`files/index.json` is a list, one object per stored file a ledger event names by
`files://sha256/<hex>`:

```json
{"sha256": "<hex>", "path": "files/sha256/<hex>", "mime_type": "application/pdf", "size": 123,
 "created_at": "…", "origin_uri": null, "events": ["<message id>", …], "missing": false}
```

A file the store no longer holds is listed with `"missing": true` and no `path`.

## 3. `manifest.json`

| Field | Meaning |
|---|---|
| `export_version` | `1`. Changes on any change a reader could notice (§4) |
| `format` | `docs/specs/export-format.md` |
| `plaintext`, `notice` | `true`, and the plain-words warning shown by the command |
| `ppma_version` | the PPMA that wrote it |
| `space` | the exported space |
| `exported_at` | when (UTC) |
| `state_version` | the space version of the state snapshot |
| `ledger_head` | the last exported ledger `seq` (0 when empty) |
| `left_out` | `{"credentials": n}` |
| `counts` | `about_me`, `internal`, `entries`, `retired_entries`, `skeleton_nodes`, `decisions`, `commands`, `other_state`, `events`, `files`, `missing_files` |
| `members` | every member path of the zip |

## 4. Versioning

A reader checks `export_version` first. Within one version, fields may be **added** (a reader
ignores what it does not know, as with the contract). Moving, renaming, retyping or removing a
member or field, or changing what a file holds, bumps `export_version`, and this document records
the change in a history section. An encrypted or redacted store (ADR-0035 §3) still produces this
format.
