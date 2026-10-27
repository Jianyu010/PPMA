- 2026-10-28 — **What is now true (#154)**: the Core now asks a closed choice, so the System-1
  lane has real traffic. `command.exit_check` is an `OptionsShape` ask through the new
  `Asks.options` — `keep_hour`, `keep_day`, `keep_week`, `act`, `let_go`, and `unsure` as the
  abstention (#155) — and HyperAgent routes it to the `system1` slot, keeping the pool's
  headroom for it while System-2 work floods. The verdict and the horizon ride in the option (a
  closed answer has no fields), so the Core maps the option to the entry's `until` and writes
  the reason from it, and the ask carries a five-second deadline of its own
  (`exit_check.EXIT_SECONDS`). An abstention, a slot the pool refused at that deadline, or a
  failed call is answered by the deterministic rule: keep the entry for `RECHECK` (24 hours),
  with `skipped` set when the ask failed, so the facade records the miss — S1 never waits, and
  a missed check costs one day rather than a lane's trigger retry.
  `tests/core/commander/test_exit_check_under_flood.py` is the issue's acceptance test: System-2
  work holding its share leaves the check answering inside its deadline, and a saturated lane
  is answered by the rule inside it too, with nothing sent and nothing charged.
