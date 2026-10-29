- 2026-10-29 — **The local-model ADR is 0052, because `main` published a 0051 of its own (#1767)**:
  merging `main` into this branch put two ADRs numbered 0051 in one tree — `main`'s
  `0051-reviewed-mission-pr-progression.md` (from #2037, reviewed repairs advancing the same PR)
  and this branch's "Optional local models, task admission, API-only control and measured
  performance". As in the earlier moves (0047 → 0048 → 0049 → 0050 → 0051), `main`'s number stays
  and this branch's ADR moves: it is now `docs/adr/0052-optional-local-model-task-routing.md`, with
  its heading renamed, and every reference to it moved with it across twenty-one files — the README
  row, `ARCHITECTURE.md`, `docs/contract.md`, `docs/specs/hyperagent-runtime-settings.md` (including
  the `#amendment-1-…` anchor link), two `docs/plans/`, four dated `docs/status/` notes, and the
  citations in six modules and five test files. The three citations `main` owns — the code
  connector's "See ADR-0051" in `ARCHITECTURE.md`, "Publication progression (#2003, ADR-0051)" in
  `docs/contract.md`, and the ADR's own heading — still name 0051 and nothing else. Nothing in the
  ADR's text changed and no code behaves differently; only the number an older citation resolves to
  does, which matters because the number it resolved to before is a different document that exists.
  The owner's copy of the handoff outside this repo still calls it ADR-0051 and is not ours to edit.
