- 2026-10-22 — **A hung filter lift lets go, the stopped fold keeps its state, and a timeout reads
  in PPMA's words (#1214)**: *Stop filtering* now carries its own 30 s bound
  (`FILTER_LIFT_TIMEOUT_MS`, threaded through the client like the read's #1190 shape), so a lift
  that never answers clears `busy` instead of freezing the section — polls resume and buttons work
  again — and its message says the stop may or may not have landed before the filters are read
  again. The stopped-filters fold reads its open state from the DOM at the top of `draw()` like the
  app groups, so a redraw between the owner's click and the queued toggle event no longer folds it
  back (#1188's race); and a timed-out read or lift is described as "PPMA did not answer in time"
  instead of the browser's raw `DOMException` text.
