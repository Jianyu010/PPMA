- 2026-10-27 — **Notices and briefs in the home feed can be dismissed (#647)**: their cards now
  have *Dismiss*, and `POST /_local/feed/{id}/dismiss` accepts a delivered notice or brief as well
  as an open question. A notice already has its one outcome, so its dismissal is the inbox's own
  UI state in `<data dir>/inbox/dismissed.json` (`api/dismissals.py`): `/_local/feed` reads it
  `dismissed`, also after a restart, and no event, outcome or Core commit is made. A question still
  closes with a `dismissed` outcome the Commander learns from. Backups do not include the file.
