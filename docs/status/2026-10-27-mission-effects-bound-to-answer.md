- 2026-10-27 — **A mission's effects act on what the user's answer named, not on the model's
  plan (#111, rule 22)**: a dispatch decided on a wake that brought an answered `ui.ask` now
  records that answer on its work record (`answers_to`) and in its basis (an `answer` ref), so
  `explain` shows what the mission answers to. When the mission reports, a command (or a plan
  step) whose arguments name a different active entry than the answer showed — a recipient the
  user never named — is withheld as unmet with the reason in the decision's basis, and a plan
  with such a step is not installed. The answer is read by a consent matcher of its own (short
  names, the option the user picked, a clause that refuses a name authorizes nothing), an
  identity argument may name an entry by its claim, and the binding holds on any wake while the
  mission's work is on record, so a widening cannot be moved one wake away. Spec §8.6 and §14
  rule 22 record it; a Commander unit test and an API test run the mail case (the user answers
  "Alex", the plan writes to Jordan).
