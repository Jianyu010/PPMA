- 2026-10-22 — **A question window's close mark dismisses it at once (#1043)**: every desktop
  question window has a × (top right; the Escape key and the OS close button mean the same) that
  posts the feed's dismiss route once — the person's immediate ignore signal, so PPMA never asks
  that question again and its window never opens again — while the unattended close, the expiry,
  a question closed in the feed, *Ask me later*, "Received" and the app quitting are not
  dismissals (ADR-0038 Amendment 3).
