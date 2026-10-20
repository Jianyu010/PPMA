# ADR-0035: Personal data at rest: backup and export first; the rest when PPMA grows

- Status: Accepted (owner, 2026-10-17)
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

The first stage is a personal install: one owner, on their own machine, holding their own data,
with no user-facing data controls yet. Everything PPMA holds came from sources already on that
machine in clear (the calendar and mail stores, health exports, the files the owner imports);
whoever can read PPMA's data directory as the owner can read those too. OS disk encryption, if
the owner turned it on, covers a stolen disk for all of it alike.

At this stage two things matter to the owner: not losing what PPMA has built up (backup), and
being able to take it out (export). One copy rule matters now too: recorded model runs hold a
real space's surface and events, and today they land wherever `--cassette` points, a git checkout
included (the suite's `demo-up` writes `.data/cassettes/suite.json` in its checkout, `make soak`
writes `.ppma/soak/` in PPMA's; both gitignored, one `git add -f` from a push). Encryption inside
PPMA, forgetting, retention and the other copy rules matter once PPMA grows past one person on one
machine; until then they cost more than they protect.

### Alternatives considered

- *Do everything now* (envelope encryption with keys in the OS keychain, tombstone forgetting,
  raw payload expiry, copy rules): protects against threats a personal first stage does not
  face, at the cost of a keychain dependency, a recovery code the owner can lose, a migration and
  Core changes (a `Forget` trigger, a `redact` write port).
- *Do nothing:* the owner can neither move PPMA to a new machine safely (copying a live SQLite
  file with its `-wal` can lose recent commits) nor read what PPMA holds outside the app.
- *Dated backups kept by a retention schedule:* protect against bad data as well as a lost disk,
  but grow without bound or need a pruning policy the owner has to understand. The owner chose
  one copy, always replaced, plus the previous version's copy across an upgrade (decision 2.5).
- *Backup, export and the cassette location only, the rest deferred with named triggers*
  (chosen).

## Decision

### 1. Export: the owner's readable copy

`ppma export <path>` (and later a PPMA app button) writes a zip of JSON and files:

- both surfaces as the owner sees them (`about_me`), and every entry with its evidence;
- the skeleton with its summaries, and the decisions with their rationale and basis;
- the ledger (every recorded event) and the imported files.

It is owner-only and local (`/_local/export`, loopback, ADR-0030); no contract change (#114 q4).
It is plaintext, because it is the owner's to read and to take elsewhere; the command says so. The
zip is created `0600` (a directory PPMA creates for it `0700`), never through the umask.
The format is versioned (`export_version`) and documented, so a later import or another tool can
read it.

### 2. Backup: automatic, one copy, replaced by create-then-swap

1. **Automatic.** The running server backs itself up about every 5 minutes, and only when
   something was committed since the last backup (the manifest records the last commit it holds;
   a run with nothing newer does nothing). It is a Storage task, not a Core trigger: it reads the
   stores and changes no state. There is exactly one backup, always replaced; no dated copies.
2. **Create, check, then swap.** Each run writes a complete new copy next to the old one: the
   SQLite online backup of `ppma.sqlite` (no torn `-wal`) and a new manifest (PPMA version,
   schema, spaces, time, last commit, every file hash). It checks the copy (`PRAGMA
   integrity_check`; each file copied in this run hashed against the manifest, every listed hash
   present), then swaps it in with one atomic rename: each copy is its own directory, and
   replacing the backup root's `state.json`, which names the current copy, is the swap. Only then
   is the old copy deleted. A failed or interrupted run leaves the old copy whole; the next run
   removes its leftovers first.
3. **Files are copied once.** The file store is content-addressed: a new copy hard-links the
   files the current copy already holds and copies only new hashes; hashes the new manifest no
   longer lists go with the old copy, instead of copying every file each time.
4. **Version bumps need nothing extra.** After an upgrade the next run writes a copy in the new
   version's format and swaps it in like any other run, so the backup always matches the version
   that wrote it. There is no backup upgrade step.
5. **The previous version's copy is kept across an upgrade.** The first run after an upgrade
   moves the old version's copy aside instead of replacing it, and keeps it until the new version
   has run for 7 days and made a successful backup; then it is deleted. So there are at most two
   copies, and a bug the upgrade brings in cannot overwrite the last copy the old version made.
6. **Location.** The backup lives in `~/.local/share/ppma-backup/` by default, configurable. A
   copy on the same disk as the data directory does not survive that disk, so the desktop app
   offers to move it to another disk.
7. `ppma restore <path>` puts a backup into an empty data directory (refused while a server holds
   the lock, ADR-0031) and checks it as a run does before the server starts. It takes a backup made
   by the same or an older PPMA (an older one goes through the normal startup migration, like an
   old data directory) and refuses one made by a newer PPMA. `Core.start`'s catch-up handles the
   time that passed (ADR-0031 point 4).
8. `ppma backup <path>` stays as a manual one-off: the same layout written once to another place.
9. A backup holds the data as PPMA does: in clear, created `0700`/`0600` like the data directory.
   Copying the data directory with the server stopped stays a valid backup, and so does the
   owner's OS backup of it; the docs say the server must be stopped for a plain copy.

### 3. Recorded model runs live in the data directory

1. With `--inference record`, `--cassette` defaults to a new file under `<data dir>/cassettes/`
   (the data directory is `~/.local/share/ppma`, ADR-0031); a bare name resolves there too, for
   record and replay.
2. `--inference record` refuses a cassette path inside a git work tree unless the run is marked
   synthetic with `--synthetic` (its data is made up). No profile implies it: `--profile fake`
   needs the flag as well. `make soak` passes `--synthetic`; the suite's `demo-up` uses the
   default or marks its synthetic take itself.

### 4. Deferred, until PPMA grows

| Deferred | Comes back when | The shape it starts from |
|---|---|---|
| Encryption inside PPMA | several people on one machine, backups or sync leaving the machine, a hosted deployment, or forgetting in old backups | envelope encryption: a master key in the OS keychain (as #325 and the bridge vault in PR #423) wrapping a key per space and per source; crypto-shredding an app or an import |
| Forgetting (a fact, an import, an app, everything) | user-facing data controls, more than one user, or a legal ask | a Core commit through a `Forget` trigger and a `redact` write port; tombstones keep ids, actors, times and links and drop content; invariant 9 keeps who, when and links, not content |
| Raw payload expiry | the database grows enough to matter, or forgetting arrives | spec §11: a raw event no entry points to loses its payload after a grace period; envelope and skeleton stay |
| The other copy rules (a hygiene check for cassettes committed to a repo, no payloads in logs, log rotation, engines without transcripts) | anyone other than the owner runs PPMA on real data, or logs leave the machine | the cassette rule of decision 3 |
| A disk-encryption check on start, `secure_delete` | with encryption or forgetting | |

Backup and export must not make any of these harder: the export format and the backup manifest
carry `export_version`/schema so an encrypted or redacted store can still produce them later.

## Consequences

- The owner can move PPMA to a new machine, recover from a lost disk once the backup is on
  another disk (decision 2.6; the default shares the data directory's disk), with at most about 5
  minutes of commits lost, and read everything PPMA holds about them outside the app, without
  remembering to back up. No new dependency, no Core change, no contract change.
- A real space's recorded model runs no longer land in a checkout by default.
- At rest, PPMA's data stays as protected as the machine: `0700`/`0600` and whatever disk
  encryption the owner uses. A stolen unencrypted disk or an unencrypted backup exposes it. The
  docs say so.
- The owner cannot forget part of the data; they can delete the data directory.
- The ADR's inventory found two defects that are not features and are filed on their own,
  outside this decision: mission workspaces are never removed (`Sandbox.remove` has no caller,
  #455), and the desktop log grows without bound (#456).
- The deferred table is where a later ADR starts; it does not decide those designs.
- One copy on another disk protects against a lost disk, not against bad data within a version: if a bug or a
  wrong commit damages the live data, the next run copies the damage within 5 minutes; the
  integrity check catches a corrupt file, not wrong content. Only an upgrade keeps an older copy
  (decision 2.5).

### Follow-up implementation issues

1. #461 (done): automatic backup (the 5-minute run when something was committed, create-check-swap,
   the content-addressed file copy, the previous version's copy across an upgrade, the
   configurable location), `ppma backup <path>` as a one-off, and `ppma restore` (same or older
   version through the startup migration; newer refused).
2. #462 (done): `ppma export` and `/_local/export`, with a documented, versioned format, created `0600`.
3. #463: the cassette default under `<data dir>/cassettes/` and the git-checkout refusal with
   `--synthetic` (`make soak` passes it; the suite's `demo-up` follows).
4. #464: the PPMA app's buttons: export, restore, backup status and location (after #461, #462).

## Amendment 1 (2026-10-20, owner; #900)

**Why.** The nightly soak runs on one machine (hp-laptop, ADR-0021 Amendment 3 point 3), and its
report, log and cassette stay in `SOAK_DIR` there (decision 3; the inventory above). A developer
without access to that box cannot read what the model was asked and answered. Publishing the
night's results makes a green night reviewable from the run page.

1. **A synthetic cassette may be uploaded.** A cassette whose header marks it synthetic
   (`synthetic: true`, made-up data, `--synthetic`, #463) may be uploaded as a CI artifact of the
   private repository, kept 30 days, so developers without access to the CI machine can read the
   model's questions and answers. The workflow checks the header and uploads the cassette only
   when it is marked synthetic.
2. **A night whose cassette is not marked synthetic is never uploaded.** The workflow reads the
   header and, when it is not synthetic, uploads nothing of that night: not the cassette, the
   report or the log, which may carry the same content (a `::warning::` says so). No real space's
   data leaves the machine.
3. **The live tests' log is published.** `live.log` (`make live`, tests/live) goes up too: the
   live tests post only fixed, made-up events into a temporary data directory, so the log holds no
   real data. A live test that reads anything from a real space must not run in the nightly.
4. **Everything else in the copy rules stands.** `--synthetic` is still required to record into a
   git work tree (decision 3.2); the cassette still lands under the data directory or `SOAK_DIR`;
   the data directory's `0700`/`0600` protections are unchanged. This only lets a synthetic
   recording travel as a private CI artifact; it narrows nothing.

The upload never fails the night: the workflow's artifact step is `continue-on-error`, and the
same run ends with a summary of its result and artifact in `$GITHUB_STEP_SUMMARY`.
