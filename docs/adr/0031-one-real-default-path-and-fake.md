# ADR-0031: One real default path and `fake`; the demo profile is removed

- Status: Accepted (2026-10-17, owner decision on #113). Points 4 and 5 answer that decision's
  open points and are Proposed until the owner confirms them.
- Date: 2026-10-17
- Issues: #113 (decision), #354 (file import), #330 / PR #338 (the soak), #283–#288 (the app)
- Supersedes: #113's first proposal, a third `real` profile next to `fake` and `demo`
- Amends: ADR-0021 (conformance also runs against the default path)

## Context

`ppma serve` had two profiles. `fake` is the in-memory mock for CI, conformance and app
developers. `demo` was SQLite plus the scenery of a replayable take: a director-moved virtual clock
(`/_demo/clock`), `/_demo/reset`, an inbound sequencer that held every message for a quiet window
to fix the ledger order, `SequentialIds`, take directories with `--resume`, a settle timeout and a
demo epoch. The installed app (ADR-0027) needs a path that keeps what it learns, and it ran `fake`
because nothing else fit.

With a model backend a fixed trace is never reproducible (#330), so the demo scenery has nothing
left to do. A test with a model loads a prepared history through an import session, performs one
action and checks errors, liveness and call counts.

## Decision

1. **Two ways to run `ppma serve`.**
   - **Default** (no `--profile`): the real path. SQLite in one fixed per-user data directory,
     `~/.local/share/ppma` (`--data-dir` overrides it, for tests only), wall clock, ULIDs, every
     space marked in the system space recovered on start. `--agent`, `--agent-model`,
     `--inference`, `--cassette`, `--calibration`, `--plugins` and `--suite-guide` apply. A lock
     file keeps a second server off the same directory.
   - **`--profile fake`**: in memory, fresh state on every boot, the fake agent unless told
     otherwise; for CI, conformance and app developers.
   - `demo` is removed with everything that only served a replayable trace (list above).
2. **Data directory layout.** `ppma.sqlite` (ledger and state), `files/` (imported files,
   content-addressed, #354), `sandbox/` (dispatch workspaces), `ppma.lock`.
3. **Observation without demo routes.** Every profile serves three loopback, owner-only read
   routes next to the GUI's local API: `GET /_local/ledger` (the commit tap since this server
   started), `GET /_local/status` (idle / working / waiting, activities, owed work, failed
   dispatches and the agent's call tally) and `POST /_local/settle` (wait until accepted work has
   settled; no clock). They are outside the north contract (docs/contract.md §11).
4. **Restart is cheap and model-free (proposed).** Loading state, restoring open import sessions,
   seeding plug-ins and re-arming timers ask no model. A timer that fell due while PPMA was down is
   not fired one by one: plan steps and `until` checks overdue at start are marked `missed` (a
   recurring step is re-armed at its next occurrence after now; an `until` check is re-armed a
   day later, so the entry is still re-examined), overdue command expiries record the app's
   silence, all in one commit per space that leaves one wake record, so the Commander wakes once
   per space. Plan ends and an import's idle check fire as usual (no model); an interrupted import
   resumes at once from its last committed chunk. A finished import never runs again. An event
   accepted but not handled when PPMA stopped is routed again; a dispatch in flight is marked
   failed until missions can resume (#171).
5. **The app imports files as the app `files` (proposed).** The GUI's Import stores each file
   content-addressed under the data directory and posts, on the one ingestion path,
   `import.started`, one `import.item` per file (the file as a `ResourceRef` with URI
   `files://sha256/<hex>`) and `import.finished`. `files` is an ordinary app id with a registered
   manifest, not the reserved `ppma`; its id is also its URI scheme, as for every app. Storing a
   file goes through the Core (`Core.store_file`; only `core.commit` writes through a storage
   port). The agents read a `files://` URI through a resolver `bootstrap` builds from the file
   store (HyperAgent never imports Storage) and inline it up to 20 MB, the upload limit.

## Consequences

- The installed app runs the default path; `desktop.json` loses `profile` and may name an
  `agent`. What a user imports or PPMA learns survives a restart.
- `make check` runs conformance against both `fake` and the default path (`conformance-default`,
  a temporary `--data-dir`).
- The soak (#330) runs against what users run, through `/_local/*`, with no clock moves.
- Nothing can replay a take any more; the record/replay cassette still exists for demos and for
  replaying a failed soak night's answers.
- Recovery depends on the space marker in the system space; a space PPMA never committed to has
  nothing to recover.
