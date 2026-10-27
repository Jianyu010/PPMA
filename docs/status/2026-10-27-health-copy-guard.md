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
  Review round 4 sharpened the check against its own false positives and false negatives: an
  emergency number is advice only beside a way to reach it ("call 112", "dial 999", "phone 112"),
  because "Your watch recorded 112 bpm overnight." is exactly the health copy the rule is for,
  and the room is "the ER" with its article, because a filler "er" is not care; "emergencies"
  and the Traditional word for a doctor are listed so both read as care. A plan step is health
  copy when the plan binds a declared-health entry *or* when the flow that installed it carried
  such a source (`Plan.flow_sources`: the wake, the answers, the copied entries), so a plan
  installed on a health wake that binds no entry no longer slips past, and a step that copies a
  health entry's words is checked even where the owner cleared the flow. The Core's own fallback
  reply is text the user reads, so it follows the turn's language like the model's would have:
  English by default, and Simplified or Traditional Chinese, each already compliant with the
  rule (`health_fallback`).
  Review round 5 closed the two false negatives that left: the advice verbs take the number
  directly after them and `reach` is not one of them, so "Your heart rate can reach 112 bpm
  overnight." and "Call it 112 bpm if you like." are measurements again and are withheld; and the
  condition and diagnosis words are read in Traditional as well as Simplified (心房顫動, 房顫,
  診斷), since a Traditional reply is one PPMA now writes itself.
  Review round 6 closed the matching false positive on the care side: every Chinese care word is
  now read in both scripts (医院/醫院, 醫師, 急診, 救護車 beside the Simplified forms already
  listed), so a compliant Chinese notice that names a hospital, a physician, urgent care or an
  ambulance is not withheld for lacking a doctor, and a converse reply is not re-asked and replaced
  for it.
