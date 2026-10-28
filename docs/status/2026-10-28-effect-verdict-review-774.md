- 2026-10-28 — **What is now true (#774, #1810)**: a mission's review is continued by what the
  app itself reports about the effect the mission proposed. The review of a report still runs
  before the Commander issues the commands the report asked for, so it usually reads no answer
  yet; when the app's event names the effect's item, that same ingest continues the review on the
  mission's Worker — a `verdict` transcript message saying the app confirmed the item or reported
  it gone — and every answer is appended, the earlier verdict staying as written. A confirmation
  does not change the verdict. Silence inside the effect's window is stated with its reason and is
  not a failure. A contradiction makes the transcript say `held`, naming the app's record, and
  wakes the Commander with the `effect_contradicted` wake kind, the proposing dispatch and the
  command as refs and one plain sentence saying what the app reported; the Commander decides what
  the mission's outcome really is, and the mission does not count as having failed on its own
  (no topic drift). No model is asked for any of it: the check is deterministic over the
  committed effect records. A report whose effect has no app answer reads exactly as before.
