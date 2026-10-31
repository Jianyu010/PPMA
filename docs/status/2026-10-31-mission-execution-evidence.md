- 2026-10-31 — **A completed mission result carries what its engine actually executed (#1466)**:
  the worker appends one content-free `PPMA observed: …` evidence line naming the selected
  engine, last phase and tool call/result/failure counts, and says explicitly when an
  instrumented engine reported no tool call — its report, not proof that none ran — so the Core
  can tell an executed result from narration.
  Counts only: no prompt, argument, path, output or exit status is retained, and a harness that
  reports no observation adds nothing rather than claiming a zero (ADR-0047 Amendment 2).
