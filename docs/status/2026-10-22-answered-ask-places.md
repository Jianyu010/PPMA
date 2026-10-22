- 2026-10-22 — **Answering PPMA's question about an unplaced response lets it act (#1117)**: an
  entry PPMA marked unplaced (rule 12, ADR-0032) counts as accounted for once the user answers a
  `ui.ask` about it, and the answered ask is a valid premise (ADR-0032 Amendment 2). Before, the
  user chose "move the tennis match" and every move was withheld. A dismissed or unanswered ask
  still places nothing, and so does a denial ("No, I never sent that"): read clause by clause, so
  "Move it to 5:30, not 4:30" still goes ahead.
