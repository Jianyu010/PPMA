- 2026-10-26 — **The cadence documents match the decisions and the code again (#1487)**: the
  spec, the standard and the scenario catalogue stop disagreeing with each other. Spec §13 gains
  **D12**, recording the placement exceptions the owner accepted in the catalogue (§5.1): the GUI
  main path runs nightly on the fake profile, which means its case is set to the nightly tier in
  `case.yaml` while it stays `probation` — a run selects cases at or below its own tier (§7.1),
  so a weekly-tier case would never be selected by the nightly — and the weekly promotion makes
  it count; `core-intake-filters`/`core-surface-size` keep a weekly `floor_reason`. §12's GUI
  note and the catalogue's `web-request-box` row now say the case is still weekly and on
  probation. §8.1 states the **report-only mechanism** it already implements (`REPORT_ONLY` in
  `tests/scenarios/invariants.py`: name → `since`/`until`, a failing `Result` recorded as
  `report_only` in `run.json`, removal by PR), and §8.1's `events_decided` row now says a held
  event counts as decided (its hold is a ledger decision naming it as trigger,
  `core/facade/filtering.py`) while a filter probe does not. §11.1 requires a floor-meeting
  manual case to name a **required** row (an optional D10 row never stands in for coverage) and
  scopes every manual sign-off to required rows; §5.1 lists `fake` among the backend labels.
  §11.2 says the PR gate leaves report-only mode when #1292 says so, not "when D2 switches them",
  and §15 says the release-week biweekly also writes the reservoir index and opens the
  promotion PR. The standard gains the same biweekly-standing-in rule (§3.1), the nightly-tier
  scoping of the deterministic-case minute budget (§11.2), a no-model-backend label item (§12.2),
  required-row sign-offs, and a §9.1 paragraph on adopting a new invariant report-only. The
  catalogue's legend now says ★ marks a **main-path anchor whose own tier decides the cadence**
  (several are weekly), its backends family has **four** cases not three, the name mapping from
  the standard's invariants to PPMA's is explicit, `gui_clean` is defined as a
  scenario-specific invariant, `engine-not-cleared-refuses` uses `setup.engine_clear: []`,
  decision 4 says none of the twelve is waivable, and the seeded `gui-controls` scenario is
  accounted for (its `settings-controls` case counted once under `gui`, the scenario retired
  with a reason once the planned GUI scenarios carry it).
