- 2026-10-28 — **A notice no longer announces work whose command was withheld (#1765)**: when an
  effect or a claim (`code.claim_issue`) on the same work is withheld in a decision, the Commander's
  `ui.notify`/`ui.deliver_brief` about that work is withheld too (`WITHHELD_EFFECT_NOTE`), and the
  Core sends one plain-words "I did not go ahead" notice naming the app, the tool and the kind of
  check (privacy settings, someone else's hold, another check), never the withheld content. A
  claim that goes out and a notice beside no effect are unchanged (spec §8.2 Effect notices).
