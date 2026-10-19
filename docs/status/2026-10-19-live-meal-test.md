- 2026-10-19 — **The live meal test dates the lunch to today and checks the command it causes
  (#595, #596)**: `diet.meal_logged` carries `logged_at` 30 minutes before the test starts (UTC,
  timezone-aware), so every nightly covers "a lunch today leaving ~450 kcal"; after the run
  settles the test re-reads `/stream?app=diet` from the ledger start until the last decision's own
  command arrives (its `commands/<id>` records carry `decision_id`), asserts it targets `diet` and
  matches the issued id/type — conditional on the decision not being a noop — and `about_me`
  hold a statement naming the lunch (lunch/cheeseburger/fries/1450), not a merely non-empty view.
