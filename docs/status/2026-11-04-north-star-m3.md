- 2026-11-04 — **The north-star numbers are reportable at every milestone from PPMA's own
  records (#181)**: `ppma attention --days N` reads the running server's owner-only
  `GET /_local/metrics/attention` and prints each UTC day's explicit inputs, the autonomous share
  of executed actions, questions asked and unwanted (dismissed or expired unanswered), and the
  outcome-proxy Brier score, with the issue's targets (at most 3 inputs and 1 unwanted
  interruption a day) counted over whole days only. The 2026-11-04 report over 14 days: 184
  explicit inputs, 8 of 13 whole days over target; autonomy 6 of 24 executed actions (25%);
  4 questions, none unwanted; outcome-proxy Brier 0.219 over 25 samples. Every figure is a proxy
  from durable records, never a user rating, and the inputs include this machine's setup and
  mission traffic.
