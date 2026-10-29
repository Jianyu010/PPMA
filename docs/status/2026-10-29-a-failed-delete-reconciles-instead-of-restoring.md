- 2026-10-29 — **A failed local delete reconciles with a newer save, a running removal and
  today's policy version (#2034)**: `delete_local_model` released the binding, awaited the reply
  drain and the runtime's removal without the routing locks, and on failure wrote the captured
  pre-release snapshot straight back. Three faults came from that one write. A save made while the
  delete waited was overwritten by the older state, so the owner's newer preference or binding
  vanished from `engines.json` and the card. A cancelled request ran the same restore although the
  thread deleting the model could not be stopped, rebinding the engine to files that were still
  going away. And the snapshot carried the `policy_version` it had been *loaded* with, so a
  migration-pending file was written back as un-migrated while this process believed it had
  migrated — the next start read it as `enabled=False` and asked for the migration again. The
  restore is now a reconciliation: `_persist` advances a routing revision, the delete captures what
  its own release left, and the restore steps aside when anything wrote after it. The removal is
  shielded and its own answer decides — a caller that goes away no longer rebinds, and the record
  is marked removed and the runtime stopped once the daemon confirms. The restored settings are
  persisted with today's `POLICY_VERSION`, so memory and disk agree. Three tests are red before
  this change, one per case.
