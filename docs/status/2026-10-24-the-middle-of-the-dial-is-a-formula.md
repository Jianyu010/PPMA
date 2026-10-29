- 2026-10-24 — **The middle of the dial is decided by §10's formula, not by a branch (#773 §20
  R06/R13)**: positions 1–99 used to fall through to "ask the API first" as a hand-written
  comment, and the comment's own reason had gone stale — it said no profile store existed, which
  stopped being true when §18.3's per-engine profile landed. The comparison §10.3 point 4
  describes is now code: `lambda(s) = s / (100 - s)`, `r_local` as the worse of the agreement and
  anchor Wilson lower bounds, and two `J` values that price the whole foreground path (expected
  fallback and amortised comparison included) against a required price version. The local model is
  asked first only when the profile's preconditions hold and `J_local < J_api`; equal cost starts
  with the API. Today every middle position still starts with the API — no sufficient profile and
  no price version — but it says which of the two it is missing, and the day pricing lands the
  order changes by supplying figures rather than by rewriting a rule. Part of #773.
