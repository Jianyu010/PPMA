- 2026-11-02 — **The settings walk proves the interruption pins it saves (#1293)**: alongside
  the timezone and proactivity routes, a `local` predicate may now name `interruptions`
  (`/_local/interruptions`) in `tests/scenarios/shapes.py`. The weekly `settings-controls` case
  fills *Quiet hours start*/*end* and *Daily interruption limit*, clicks *Save and pin*, and then
  requires `quiet_hours.start`/`end`, `cap` and `quiet_source: pinned` back from that route, so a
  form that only redraws its own "saved" message fails. `gui_browser` `fill` now accepts a
  `spinbutton` (a bounded number input is filled with text like a textbox) and still refuses
  `slider`, `button` and every other role. A `wait: settled` follows the Eager preset because the
  dial's own `PUT` re-renders the interruption form underneath it. The case stays `probation`
  until #1283's owner policy and a fresh weekly run on the exact SHA; the issue stays open.
