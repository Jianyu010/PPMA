- 2026-10-28 — **What is now true (#774, #1808)**: an effect the Commander commits on a mission's
  report names that mission on its own record. `WorkRecord.proposed_by` and `Plan.proposed_by`
  carry the dispatch work ids whose reports the issuing decision answered; the facade reads them
  off the `mission_report` wake records (the ref that names the answered work, checked against
  the work records in the snapshot), never off what the model wrote, and a step the plan fires
  copies them onto its command's record. Both default to `()` — work no mission proposed, and
  records written before the field — and nothing renders them, so no prompt changes. The
  attribution the closed loop needs is now stored; attributing an app's event to the effect it
  confirms, and reading that in the mission review, are #1809 and #1810.
