- 2026-11-06 — **The biweekly depth rows exist as scenario content and matrix bindings (#2055)**:
  the M6 biweekly slice of the cadence catalogue (owner plan 2026-10-29 §8.3) is now checked
  in. New scenario `tests/scenarios/biweekly-endurance/` (floor biweekly) holds four rows:
  `mixed-session-compressed` (app events plus a user request across a graceful restart, an
  engine-outage leg and a SIGKILL, every accepted effect decided exactly once),
  `large-history-burst-compressed` (48 attachment-sized notes decided once with the direct
  request still answered and its queue delay recorded), `repeated-outage-shutdown` (two
  outage/shutdown cycles, ten bounded dead-engine calls pinned, nothing re-issued), and
  `disk-full-commit-rolls-back` (an in-suite storage probe: a full-disk COMMIT rolls the
  whole unit of work back and the store recovers). `missions-dispatch-kinds/sandbox-escape-
  refused` probes that an injection-bearing document is framed as untrusted verbatim data,
  traversal dispatch ids are refused and an escaping artifact fails the dispatch. The two
  provider rows (`backends-same-answer/meal-photo-on-each-backend`, `cli-engine-request-
  sandboxed`) are documented biweekly rows awaiting disposable accounts. Manual checklists:
  new `core-confidence/native-questions-notifications-focus`, new `trace-long-use`
  (`new-user-zh-planning` in zh, `education-cross-app-week`), `semester-long-trace` gained
  the AC6 compressed-labelling and same-SHA five-day boxes, and `chat-mission-publication`
  gained checkbox items. Both release-matrix manifests bind every new checklist (required
  Windows rows, optional macOS rows, D10) with pinned case hashes and `required_checks`, and
  the synthetic demo sign-offs/report regenerate green. impact.yaml and coverage.yaml
  register the new rows at the biweekly tier (five new capabilities, exact hash pins). The
  wall-clock multi-hour/RSS/disk-bound, real-provider (R) and physical target-host evidence
  stays honestly BLOCKED: no live lane, disposable accounts or target hosts exist yet, and
  the benchmark-pack promotion gate belongs to #2054 (this PR implements everything that
  does not consume #2054's gate decisions). Physical receipts await the 2026-11-10
  biweekly week; #1370 is untouched per its update contract.
