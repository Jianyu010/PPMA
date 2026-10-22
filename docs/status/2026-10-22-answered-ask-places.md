- 2026-10-22 — **Answering PPMA's question about an unplaced response lets it act (#1117)**: an
  entry PPMA marked unplaced (rule 12, ADR-0032) counts as accounted for once the user answers a
  `ui.ask` about it, and the answered ask is a valid premise (ADR-0032 Amendment 2). Before, the
  user chose "move the tennis match" and every move was withheld. Only an option the user picked counts; free text, a
  denial, or a dismissed or unanswered ask still places nothing.
