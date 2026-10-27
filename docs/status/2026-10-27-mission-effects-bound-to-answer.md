- 2026-10-27 — **A mission's effects act on what the user's answer named, not on the model's
  plan (#111, rule 22)**: a dispatch decided on a wake that brought an answered `ui.ask` now
  records that answer on its work record (`answers_to`) and in its basis (an `answer` ref), so
  `explain` shows what the mission answers to. When the mission reports, a command (or a plan
  step) whose arguments name a different active entry than the answer showed — a recipient the
  user never named — is withheld as unmet with the reason in the decision's basis, and a plan
  with such a step is not installed. What the answer showed is read from the user's side only:
  the entries their question was about, the ones their answer names, and the option they picked
  — never the dispatch's own `about`, which the model writes with the plan (review F4). The
  answer is read by a consent matcher of its own: short names, the option the user picked, a
  refusal word ("not", "instead of", "rather than", "didn't mean") governing only the words
  just after it, and a capitalized word read as the start of a name only when it names no entry
  itself (F1, F7). An identity argument may name an entry by its claim, and the binding holds on
  any wake while the mission's work is on record — an open dispatch included — and for an effect
  that names no entry at all, so a widening cannot move one wake away, hide in an empty `about`,
  or move into a plan installed before the report (F2, F5, F6). The refusal names the ask of the
  mission the effect serves (F8). Spec §8.6 and §14 rule 22 record it; a Commander unit test and
  an API test run the mail case (the user answers "Alex", the plan writes to Jordan).
