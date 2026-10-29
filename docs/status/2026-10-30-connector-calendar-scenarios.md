- 2026-10-30 — **Weekly connector-calendar scenario slice is executable offline (#2050)**:
  the new reviewed `tests/scenarios/connector_entrypoint.py` runs a connector case end to end
  with zero model calls: a fresh strict-auth PPMA serves on loopback, the owner provisions the
  real `ppma_gcal` connector exactly as calendar conformance provisions its driver (real
  manifest, minted app token, `user.request` labelled `general`), and the connector's own SDK
  runtime executes against the `FakeCalendar` stub upstream. Cases declare a narrow DSL
  (`setup.connector`/`grant`; `request`/`wait: settled`/`sync: true` steps; `ledger`/`feed`/
  `upstream`/`artifact` predicates) refused before any build. Two probation weekly cases land
  under `tests/scenarios/connector-calendar/`: `gcal-add-block-verified-upstream` (one
  `gcal.add_block` executes upstream once, its echo is deduplicated — no `gcal.event_changed`,
  no `gcal.write_verified` — and no token leaks) and `gcal-revoked-grant-add-refused` (a
  revoked grant is asked twice — GoogleHTTP's one 401 refresh — refused both times, leaves no
  upstream record and an explained rejected outcome). New mechanism shapes (`sync` step,
  `upstream` predicate) fail closed in `tests/scenarios/shapes.py` with negative tests. The
  weekly lane stays report-only and probation; Gmail/Outlook/Obsidian/Anki/code/feishu
  journeys and the real-provider rows remain follow-up slices.
