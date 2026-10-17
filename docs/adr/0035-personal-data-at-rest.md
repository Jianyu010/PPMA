# ADR-0035: Personal data at rest: copies, retention and export now; encryption and forgetting later

- Status: Proposed
- Date: 2026-10-17
- Issues: #435 (this decision), #114 (retention, export and deletion; this ADR answers it),
  #178 (green light for real personal data, closed by ADR-0033), #137 (bridge; its vault is the
  key precedent), #325 (engine secrets in the OS keychain)
- Related: ADR-0007 and invariant 9 (provenance), ADR-0025 (entries, evidence replicas),
  ADR-0029 (mission sandboxes), ADR-0030 (owner-only routes), ADR-0031 (the default path and its
  data directory), ADR-0033 (egress: labels, clearances, engine trust), spec
  `epistemic-core-v0.md` §11 (skeleton and retention)

## Context

ADR-0033 decides what may leave PPMA. Nothing yet decides how PPMA holds a real person's data on
their own machine. Since ADR-0031 every install keeps everything under one data directory, and
nothing in it is encrypted by PPMA or ever deleted.

### What is stored where (on `main`, 2026-10-17)

| Where | What | How long |
|---|---|---|
| `ppma.sqlite`, table `events` | each app event's full JSON (`message_json`): mail text, meals, vitals, `data:` resources an app inlined | for good: append-only, deduplicated on `message_id` |
| `ppma.sqlite`, table `state` | entries (claim text and data, evidence replicas with a one-line summary), skeleton nodes (a one-line summary per event, entry, decision, command, outcome, mission), decisions (rationale, basis), commands and their payloads, work and dispatch records with envelopes, import sessions, flow pins, token hashes | entries are retired, never removed; the skeleton is kept for good (spec §11) |
| `ppma.sqlite` free pages and `-wal` | old versions of rows overwritten or deleted (`secure_delete` is off) | until SQLite reuses the page |
| `files/sha256/<hex>` | imported PDFs, exports and photos, byte for byte, shared by content address | for good: `DiskFileStore` has no delete |
| `sandbox/<dispatch>/` | a mission's workspace: its context and what the agent wrote | for good: `Sandbox.remove` is never called |
| `--cassette <path>` | every ask in record mode: the whole surface, the events, the attachments and the answer | for good, wherever the path points (a git checkout included) |
| `.ppma/soak/` | soak reports and cassettes | for good; gitignored; synthetic data (#330) |
| `~/Library/Logs/PPMA/ppma.log` (desktop) | the sidecar's stdout/stderr, appended | for good, never rotated |

The directory is `0700` and the database files `0600`. That keeps other local users out and
nothing else: any process running as the owner, any backup of the home directory (Time Machine,
iCloud Drive if the owner moved it, a corporate backup agent) and a stolen unencrypted disk read
it all. Engine secrets are already in the OS keychain (#325), and the bridge vault (PR #423)
keeps a Fernet master key in the OS keyring and refuses plaintext fallbacks.

The ledger and the skeleton are permanent by design: the skeleton is what `explain` and "Why?"
read, and the substrate for learning (#52, #160). Spec §11 already reworded invariant 9:
provenance is always recorded; raw payloads may expire. v0 tracks which raw events entries point
to but deletes nothing.

### Who PPMA is for, for now

PPMA is a personal install: one owner, on their own machine, holding their own data. Everything
it holds came from sources that are already on that machine in clear: the calendar and mail
stores, health exports, the files the owner imports. Whoever can read PPMA's data directory as
the owner can read those as well. That sets how much at-rest protection PPMA itself must add
today.

### Alternatives considered

**Encryption at rest.**

1. *Rely on OS disk encryption* (FileVault, BitLocker, LUKS), and check that it is on. Free and
   transparent; protects a stolen, logged-out disk, which is the threat a personal install
   actually faces. Like every other option, it protects nothing from a process running as the
   logged-in owner.
2. *SQLCipher for the whole database.* Costs a native dependency on three platforms, in the
   installer and in CI; does not cover the file store, cassettes or workspaces; one key.
3. *Application-level envelope encryption* (a master key in the OS keychain wrapping per-space
   and per-source keys, as the bridge vault does in PR #423). Protects backups and copies of the
   data directory and allows crypto-shredding of an app or an import, in old backups too. Costs a
   keychain dependency (awkward on headless Linux), a recovery code the owner must keep or lose
   the data, a migration of existing clear data directories, and a database `sqlite3` can no
   longer read.

Options 2 and 3 add little while the originals sit in clear next to PPMA's copy.

**Forgetting.** Tombstones that keep the skeleton's structure and drop content would work with
invariant 9 (who, when and which links stay; content goes). But forgetting a single fact assumes
an owner who reviews entries and removes them by hand, and nobody does that with a second brain.
The scopes an owner would realistically ask for are "remove everything" and, later, "remove what
this app sent" or "undo that import".

## Decision

### 1. Encryption at rest: OS disk encryption, checked; PPMA encryption deferred

1. PPMA relies on OS disk encryption. `ppma serve` on the default path and the desktop app check
   on start whether the data directory's volume is encrypted, log it, and the app tells the owner
   when it is not. PPMA does not refuse to run.
2. The data directory stays `0700`, the database files `0600` (ADR-0031).
3. **SQLite hygiene:** `PRAGMA secure_delete = ON`, so rows PPMA deletes or overwrites do not
   linger in free pages.
4. **A seam for later:** payload columns (`events.message_json`, `state.value_json`) and file
   blobs pass through one encode/decode step in the storage adapters, an identity for now. Adding
   encryption later is a change to that step plus key handling, not a redesign.
5. **Encryption inside PPMA becomes worth its cost** when any of these arrives: a machine shared by
   several people, backups or sync that leave the machine, a hosted deployment, or a requirement
   to forget data in old backups. Then option 3 is the starting point (keys in the OS keychain,
   as the bridge vault and #325 already do).

### 2. Forgetting: only "delete everything" now

1. **Delete everything:** `ppma reset` (and a button under the PPMA app's settings) stops the
   server, removes the data directory (its database, files, cassettes and workspaces), after a typed
   confirmation. It is the uninstall path and the "start over" path. It needs no change to the
   Core.
2. **Deferred:** forgetting a single fact, an import or an app. When it is needed, it is a Core
   commit (invariant 3) through a `Forget` trigger and a `redact` operation on the write port,
   with tombstones that keep the skeleton's structure. Nothing in this ADR may make that harder:
   events keep their `message_id` and `source`, entries keep `shaped_by` (ADR-0033) and their
   evidence links, so a later forget can find everything an app or an import shaped.
3. **Automatic, not manual:** what shrinks PPMA's holdings without the owner's effort is the
   expiry of raw payloads (point 4), not a review of entries.

### 3. Copies: cassettes, soak reports, workspaces, logs

1. **A cassette recorded against a real space is a copy of that space.** On the default path,
   `--inference record` writes only into `<data dir>/cassettes/`, so it lives and dies with the
   data directory. `--cassette` outside the data directory is accepted only with
   `--profile fake`, in the soak, or with `--synthetic` (the owner says the data is made up); the
   cassette then carries `"synthetic": true`.
2. **Soak output stays synthetic.** The soak builds its own temporary data directory and
   history (#330); it refuses a `--data-dir` that holds a real install, and stamps its report and
   cassette `synthetic`.
3. **Never in a repo.** `make hygiene` fails on a committed `*.cassette.json` without
   `"synthetic": true`. Gitleaks does not catch personal data, so this is its own check.
4. **Mission workspaces** are removed when the dispatch reaches a final state (accepted,
   rejected or failed); a re-queued dispatch keeps its workspace until its last attempt (#171).
5. **Logs carry no payloads.** The server logs ids, types, sizes and errors, never message text,
   claims, prompts or answers; a test checks it over the system tests' output. The desktop log
   rotates (5 files of 5 MB).
6. **Engines leave no transcripts.** Claude Code runs `--no-session-persistence` and Codex
   `--ephemeral`; the opencode adapter must do the same or clean up its session store.

### 4. Retention: switch on spec §11's expiry

A raw event that no entry on either surface points to has its payload removed after a **30-day
grace** (configurable); its envelope (id, type, source, times) and its skeleton node stay, so
provenance keeps working (spec §11: provenance is always recorded, raw payloads may expire).
Entries, the skeleton and decisions are kept. Per-category retention (#114 q1) waits for real use.

### 5. Export and backup

1. **Export:** `ppma export` (and a PPMA app button) writes a readable zip of JSON and files:
   both surfaces, the entries with their evidence, the skeleton with summaries, the ledger and the
   imported files. Owner-only and loopback (`/_local/export`); no contract change (#114 q4). It
   is the owner's copy, so it is plaintext; the app says so.
2. **Backup:** the data directory is what the owner's OS backup already copies. `ppma backup
   <path>` makes a consistent copy (SQLite online backup plus the files) for a running server.
   An unencrypted backup disk holds the data in clear; that is the owner's choice of backup, and
   one of the triggers in point 1.5.

## Consequences

- No new dependency, no keychain requirement, no recovery code, no migration: a personal
  install stays as simple to run and to debug as it is today.
- PPMA's own copies stop spreading: cassettes stay in the data directory unless marked
  synthetic, workspaces and logs stop growing with personal content, and deleted rows leave the
  database file.
- What PPMA holds shrinks on its own (raw payload expiry), and the owner can take everything out
  (export) or remove everything (reset).
- Not covered, and said so in the docs: a stolen disk without OS encryption, an unencrypted
  backup, and forgetting part of the data. Point 1.5 names when encryption returns; point 2.2
  keeps partial forgetting possible.
- Enforced by: a storage test that `secure_delete` is on; the hygiene check on cassettes; a log
  test; a system test that a finished dispatch has no workspace.

### Follow-up implementation issues (filed on acceptance)

1. SQLite `secure_delete`; rotate the desktop log; the encode/decode seam in the storage adapters
   (small, can go first).
2. Remove mission workspaces on a dispatch's final state.
3. Logs carry no payloads: audit and a test.
4. Cassettes in the data directory on the default path, `--synthetic`; the soak refuses a real
   install; hygiene check on committed cassettes.
5. Raw payload expiry (spec §11) with a 30-day grace.
6. `ppma export`, `ppma backup`, `/_local/export` and the app button.
7. `ppma reset` and the app's "delete everything" button.
8. Disk-encryption check on start (desktop and `ppma serve`).
9. The opencode adapter leaves no session store behind.

Deferred, each with its own issue when a trigger in point 1.5 arrives: encryption inside PPMA
(option 3), and forgetting a fact, an import or an app (point 2.2).
