# ADR-0035: Personal data at rest: encryption, forgetting, copies and backup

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

### Alternatives considered

**Encryption at rest.**

1. *OS disk encryption only* (FileVault, BitLocker, LUKS), with PPMA checking and warning. Free
   and transparent. Protects a powered-off stolen disk; protects nothing once the owner is
   logged in, and nothing in backups or copies.
2. *SQLCipher for the whole database.* Transparent to the stores, one key. Costs a native
   dependency (`sqlcipher3` wheels or a build) on macOS, Windows and Linux, in the installer and
   in CI; does not cover the file store, cassettes or workspaces; and one key for everything means
   nothing smaller than the whole install can be shredded.
3. *Application-level envelope encryption.* A master key in the OS keychain wraps data keys;
   the stores encrypt payload columns and file blobs (AES-GCM through `cryptography`, already a
   dependency of the bridge). Ids, sequence numbers, state keys and times stay in clear, so the
   stores keep working as they do. Costs a pure-Python-binding dependency, a few microseconds per
   row, and the database is no longer readable with the `sqlite3` shell. Its gain: keys can be
   scoped, so destroying one key forgets everything it encrypted, in old backups too.

**Forgetting.** Hard deletion breaks the skeleton and `explain`. Tombstones keep structure and
drop content. Crypto-shredding alone works only for scopes that have their own key. Compaction
rewrites history and loses provenance.

## Decision

### 1. Encryption at rest: envelope encryption with keys in the OS keychain

1. **One master key per install** lives in the OS keychain (macOS Keychain, Windows Credential
   Manager, Secret Service/kwallet), non-synchronising, under the data directory's path as the
   account, through the same secure-backend check as the bridge vault: no plaintext or file
   fallback. No keychain means `ppma serve` refuses to start on the default path, with one
   exception, `PPMA_DATA_KEY` (a key in the environment), for headless installs and tests.
2. **Data keys** are random 256-bit keys, stored in the database wrapped by the master key:
   - one **space key** for the space's `state` values;
   - one **source key** per (space, source) for raw payloads: the `events.message_json` of each
     source app, and the file blobs an import brought in. An import session is its own source,
     so an import can be forgotten as a whole.
3. **What stays in clear:** space ids, `seq`, `message_id`, state keys, versions, times, and the
   envelope fields routing needs before decryption (`type`, `source.app`). Everything a person
   said or an app reported is ciphertext.
4. **The file store** encrypts each blob with its source key. Content addressing stays on the
   plaintext digest, kept in the per-space index only (not as the blob's file name), so the
   same photo sent twice is still one file within a source.
5. **OS disk encryption** stays the floor: the desktop app and `ppma serve` check it on start and
   tell the owner when it is off. PPMA does not require it.
6. **SQLite hygiene now, with or without keys:** `PRAGMA secure_delete = ON` and a
   `wal_checkpoint(TRUNCATE)` after every forget, so old row versions do not linger in free pages.
7. `--profile fake` stays in memory and unencrypted.

*Cost:* one dependency (`cryptography`) in the core; keychain prompts on first run on some
Linux desktops; losing the keychain entry loses the data unless the owner kept the recovery code
(point 5); the database needs `ppma inspect` instead of `sqlite3` for debugging.

### 2. Forgetting: tombstones keep the structure, content goes

The owner can forget, through owner-only routes (ADR-0030) and the PPMA app:

| Scope | What happens |
|---|---|
| **a fact** (one entry) | the entry and every node whose text came from it are redacted (below) |
| **an import** | the import's source key is destroyed; its events, files and what they shaped are redacted |
| **an app** | the app is unlinked first (its token revoked, so it cannot resend); then its source key is destroyed and what it shaped is redacted |
| **the space** | every key of the space is destroyed and its rows and files deleted; the space is gone |

**Redaction** keeps a node's id, kind, times, actor (`app`, `type`), labels and links, and
replaces its text and data with a marker: "forgotten by the owner on <date>". It applies to:

- the ledger rows of the forgotten events (envelope kept, payload replaced; the `message_id`
  stays, so a resend of the same event is deduplicated and does not come back);
- the entries those events shaped (`shaped_by`, ADR-0033, and evidence links): an entry whose
  evidence is all forgotten is retired and redacted; an entry with other evidence loses the
  forgotten replicas and is re-judged by the next jurisdiction pass ("evidence withdrawn"), since
  its claim text may repeat what was forgotten;
- skeleton summaries, decision rationales and command payloads whose node links to a redacted
  node, one hop out. Further hops keep their text: they were written from the redacted node's
  summary, not its payload, and a fixed one-hop rule keeps a forget predictable;
- file blobs, cassettes of the space (all of them: a cassette cannot be redacted record by
  record) and finished mission workspaces.

A forget is a **Core commit** (invariant 3): a new `Forget` trigger, handled model-free, records
a skeleton node "the owner forgot <scope>" linked to what it redacted. Storage gains a write-port
operation, `redact(space, message_ids)`, that only `core.commit` may call. The ledger is
append-only except through it.

**Invariant 9 restated.** Provenance is the record of who, when, which links and which rule, and
it is always kept. Content may be forgotten by the owner or expire (point 4). After a forget,
`explain` still walks every link and says "relied on something the owner forgot on <date>"
(`explain` already renders a missing node as "something no longer on record").

**What forgetting cannot reach,** said in the forget dialog: the app's own copy (the owner
deletes it there), what an engine vendor already received (ADR-0033 decides what was sent; the
decision's `model` refs say which engine saw it), and old backups of a redacted single fact
(a fact has no key of its own; old backups of an import, an app or the space are unreadable once
the key is gone).

### 3. Copies: cassettes, soak reports, workspaces, logs

1. **A cassette recorded against a real space is that space's data.** On the default path,
   `--inference record` writes only to `<data dir>/cassettes/`, encrypted with the space key,
   kept 30 days and deleted by any forget in the space. `--cassette` outside the data directory
   is accepted only with `--profile fake`, in the soak, or with `--synthetic` (the owner says the
   data is made up); the cassette then carries `"synthetic": true`.
2. **Soak reports stay synthetic.** The soak builds its own temporary data directory and its
   own history (#330); it refuses a `--data-dir` that holds a real install, and stamps its report
   and cassette `synthetic`.
3. **Never in a repo.** `make hygiene` fails on a committed `*.cassette.json` without
   `"synthetic": true`. Gitleaks does not catch personal data, so this is a separate check.
4. **Mission workspaces** are removed when the dispatch reaches a final state (accepted,
   rejected or failed); a re-queued dispatch keeps its workspace until its last attempt (#171).
5. **Logs carry no payloads.** The server logs ids, types, sizes and errors, never message text,
   claims, prompts or answers; a test asserts it over the system tests' output. The desktop log
   rotates (5 files of 5 MB).

### 4. Retention: switch on spec §11's expiry

Raw payloads expire as spec §11 designed: a raw event no entry on either surface points to is
redacted after a **30-day grace** (configurable). Entries, the skeleton and decisions are kept.
Retired entries keep their one-line claim, and their evidence replicas are dropped once their raw
events expire. Per-category retention (#114 q1) waits for real use.

### 5. Export and backup

1. **Export** (the owner's copy, readable): `ppma export` and a PPMA app button write a zip of
   JSON and files: both surfaces, the entries with their evidence, the skeleton with summaries,
   the ledger and the imported files. Plaintext by default, because it is the owner's to read;
   an optional passphrase encrypts it. Owner-only, loopback (`/_local/export`); no contract
   change (#114 q4).
2. **Backup** (to restore PPMA): the encrypted data directory is what OS backups already copy.
   On first run PPMA shows a **recovery code** once (the master key wrapped by a passphrase the
   owner writes down); restoring on a new machine, or after the keychain is lost, needs it.
   `ppma backup <path>` makes a consistent copy (SQLite online backup plus the files) for owners
   who do not run OS backups.
3. A restore does not bring forgotten scopes back: their keys are gone.

## Consequences

- Real data at rest is ciphertext under keys the OS protects; a copied data directory, a
  backup or a stolen logged-out disk does not reveal it. A process running as the logged-in owner
  with keychain access still can; that is the OS's boundary, not PPMA's.
- The owner can forget an app, an import, a fact or everything, and `explain` keeps working.
  Forget is the one place the ledger is rewritten, and only through `core.commit`.
- Cassettes and soak output cannot end up in a repo holding real data without a deliberate
  `--synthetic` lie, and a hygiene check catches the rest.
- New dependency (`cryptography`) and a keychain requirement on the default path; tests and the
  conformance run use `PPMA_DATA_KEY`. Debugging the database needs `ppma inspect`.
- Losing both the keychain entry and the recovery code loses the data. That is the price of
  keys the owner holds.
- Enforced by: the write-port rule (invariant 3) for `redact`; a storage test that no payload
  column is written in clear; the hygiene check on cassettes; a log test; system tests for each
  forget scope.

### Follow-up implementation issues (filed on acceptance)

1. SQLite hygiene: `secure_delete`, checkpoint after deletes; rotate the desktop log (small, can
   go first).
2. Remove mission workspaces on a dispatch's final state.
3. Logs carry no payloads: audit and a test.
4. Key hierarchy: master key in the OS keychain, wrapped space and source keys,
   `PPMA_DATA_KEY`, recovery code.
5. Encrypt `events`, `state` values and file blobs; `ppma inspect`; migration of an existing
   clear data directory on first start.
6. Forget: the `Forget` trigger, `redact` on the write port, the one-hop rule, re-judging
   entries with withdrawn evidence, owner-only routes and the PPMA app dialog (four scopes).
7. Cassettes in the data directory, encrypted, 30-day retention, `--synthetic`; soak refuses a
   real install; hygiene check on committed cassettes.
8. Raw payload expiry (spec §11) with a 30-day grace.
9. `ppma export`, `ppma backup`, `/_local/export` and the app button.
10. Disk-encryption check on start (desktop and `ppma serve`).
11. Check that the opencode adapter leaves no session store behind (`codex` runs `--ephemeral`
    and Claude Code `--no-session-persistence`; `opencode run` keeps sessions in its own data
    directory).
