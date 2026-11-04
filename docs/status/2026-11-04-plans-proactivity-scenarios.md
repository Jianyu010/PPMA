- 2026-11-04 — **Plans and proactivity nightly/weekly scenarios exist (#2043)**: the
  `core-plans-and-time` and `core-proactivity` scenario families joined the reservoir with
  eleven fake-row cases driven by the new `tests/scenarios/plans_entrypoint.py`: a daily
  reminder that fires once on a bounded live wall-clock timer (the nightly anchor), a
  cancellation before the due time that prevents the effect, and weekly controlled-clock
  variants for moved, recurring, missed-while-down (one recovered wake), quiet-hour and
  DST-fold boundaries; the proactivity dial's Off/Quiet holds are proven by scripted-engine
  call counts, including a plan step held while Off with the plan kept. The reservoir gained
  the `clock`/`pin`/`poll`/`assert` step kinds and `restart: {advance: N}`, and
  `ppma.bootstrap.build` accepts a `clock` (the controlled clock the stores, Core and
  scheduler read). The nightly fake lane's admission budget moved 45 → 120 (#2045's PR,
  owner review there) and, the same day, 120 → 140 as the remaining M6 nightly rows filled
  the headroom (#2043's PR, owner review there); this issue's four nightly fake cases
  reserve 16 of those minutes, and the spec text in
  `docs/specs/regression-scenarios.md` records the 140 value.
