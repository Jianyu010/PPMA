- 2026-11-03 — **A decide ask repeats each open work record once (#2296)**: every entry line on
  `SURFACE_EXTERNAL` used to carry the full `answer` of every open record whose `about` named
  it, and a dispatch can be about hundreds of entries, so one 9,608-char answer rode the ask 402
  times — 839 item lines and 3.73 MB of a 4.35 MB block on the owner's install — until the ask
  crossed the model's 1,048,568-token limit and every decide failed, permanently, because a
  failed decide never settles the answered work it saw. The per-entry open work is now a pointer
  (kind, id, title, status, since), and `OPEN_WORK`, which already carries each record once with
  its answer and `about` ids, is the only place the answer appears: the division the exit check's
  slice already makes (#1187 F1). The decide slice is measured on those pointer lines too, so a
  long answer can no longer make a small surface look over `DECIDE_SLICE_TOKENS` and slice it for
  nothing. Every other ask (the gate, the stages, a lookup) keeps the answer-bearing line, and so
  does the stable layout: its rebase rule and the labels its departed lines keep are built on it.
  Because that line is the bigger one, the stable block is measured on its own text and falls back
  to the pointer rendering past `DECIDE_SLICE_TOKENS` (and is then not stamped for the departed
  lines it no longer carries), and the menu reading's details digests are taken of the pointer
  line it renders rather than the answer-bearing one it never sends, and a slice taken without a
  handed-in size measures the pointer lines it carries instead of the answer-bearing whole.
