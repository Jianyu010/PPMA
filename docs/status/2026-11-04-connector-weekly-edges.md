- 2026-11-04 — **Weekly connector edge rows across calendar, mail/code and confirmed writes (#2050)**:
  nine new weekly fake-row cases through `tests/scenarios/connector_entrypoint.py`, now
  generalized from gcal to all seven Linux-row connectors: `connector-calendar` gains
  `gcal-conflict-freebusy-recheck` (the engine reads `gcal://freebusy`, sees the busy window
  and notifies instead of issuing the conflicting add — zero upstream inserts) and
  `gcal-move-block-scope-refused` (a block tagged by another install is not moved: rejected
  before any PATCH); the new `connector-mail-and-code` scenario covers `gmail-read-only-cursor`
  (GET-only sync, UNREAD preserved, expired history answers 404 and the cursor reset
  re-imports without duplicates), `outlook-import-resync` (one import session, then only the
  diff of a late add and edit), `code-claim-release` (owner-asked claim by PPMA's own account,
  holder reports `ppma`, release hands back) and `code-holder-race` (a competitor's earlier
  marker wins; the claim is undone upstream and the asked-path receipt is the honest
  `failed: handler refused`); the new `connector-confirmed-writes` scenario covers
  `obsidian-lifecycle-confirm` (`verified_on_disk` on the created note, then rename/delete
  sensed across double scans), `anki-deck-confirm` (per-deck cursors, stale-cursor re-read
  suppressed by the seen set, `verified_in_anki`) and `feishu-ambiguous-send` (the provider
  accepts, the connector dies mid-send, and the restarted SDK runtime reconciles the command
  to `executed` with the provider message_id — exactly one send upstream, uuid dedup). Asked
  tools (code claims, anki writes, feishu sends) link by address: the wiring serves the
  connector's pairing routes in the attempt's loop and the owner's `POST /_local/apps` answer
  rides the confirmation port. New step kinds: `perturb` (a registered stub/vault mutation
  between syncs); `answer` also closes app confirmations. All rows are weekly-floor, zero
  model calls, probation; `coverage.yaml` registration follows once #2300 lands.
