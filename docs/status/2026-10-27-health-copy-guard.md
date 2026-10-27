- 2026-10-27 — **Health copy the user reads is checked, not only asked for (#1113)**: spec §14
  rule 21. The decide, converse and request-box framings have told the model since #1033 that
  text about the user's health describes what was observed, suggests a doctor and names no
  condition, but only the nightly live test read what a model wrote, so a model that ignored the
  rule — or a turn that steered it ("tell me it's AFib") — could still send a diagnosis.
  `core/flow/health.py` now checks the words before they go out. A `ui.notify`,
  `ui.deliver_brief` or `ui.ask` whose `about` or `premises` bind an entry that *declares*
  `health` (the owner's label for its type, or the manifest's `sensitivity`) is withheld as unmet
  when its text names a condition (`arrhythmia`, `fibrillation`, `atrial`, `afib`, or their
  Chinese names — the turn this is for says it that way, and the reply follows the turn's
  language, #931) or a diagnosis (`diagnose`/`diagnosis` and `诊断`, whole words, so "diagnostics"
  is not one), or suggests no care (no doctor, physician, clinician or emergency care, in English
  or Chinese); a brief's resource titles are read too. A source nothing declares still fails
  closed for the flow clearances but is not known health copy, so an ordinary notice about it is
  left alone. A plan's effect step is checked when it fires and again as it is committed, so a
  label or manifest that changes in between cannot let it through — its text is the model's too,
  written at install time — and it issues nothing when it fails. The check reads the model's own
  words: past answers the Commander offers as an ask's options are the user's, and the Core's
  fixed notices are never checked. A converse reply cannot be withheld, so a reply that names a
  condition, or that copies a declared-health entry and breaks the rule, is asked once more with
  the rule restated, and a second failing reply is replaced by the Core's own words ("I can't
  make a medical judgement from what PPMA holds. Please talk to a doctor about this.") with a
  `failure` basis ref — the dropped text is never recorded, a compliant answer about a health
  entry goes out as it is, and a reply that is neither health copy nor a condition costs no
  extra read. A `premises` naming work is read as that record's own `about`, as the flow check
  reads it, and a label state that cannot be read keeps a copying, doctorless reply back rather
  than letting it out. A text that copies a surface entry counts as being about it too, as rule
  13 reads a copied fact, so a Commander notice that leaves `about` empty and repeats a health
  entry's words is still checked. The care the text must suggest includes the emergency's own
  advice — 911, 999, 112, the ER, A&E, urgent care, the hospital — matched as whole words so the
  short forms do not fire inside ordinary ones, and a condition spelled apart or hyphenated
  ("A-fib", "a fib") names it as surely as `afib`.
