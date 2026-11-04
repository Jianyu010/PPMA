- 2026-11-03 — **Required capability manifest and promotion checks implemented (#2039)**:
  `tests/scenarios/coverage.yaml` and its offline validator now enforce required capability
  obligations, exact case hashes, and nightly critical anchors independently of probation,
  quarantine, retirement, or voting lifecycle; runner and report execution state independently
  separate functional, required-coverage, recovery, performance, and legacy-rollout verdicts;
  nightly repeat-aware reservation reserves `(r + 1) * budget` for valid performance-pack cases
  (`r = 3`) and ordinary functional anchors (`r = 1`), leaving invalid bindings `NO_BASELINE`
  or `BLOCKED`; `ci_nightly_tag.py` blocks tagging when required GUI evidence is absent, skipped,
  or red; and `ci_weekly_proof.py` and `ci_cadence_checkpoint.py` bind `coverage_manifest_sha256`
  into the candidate proof and require complete required coverage, recovery, and performance
  evidence before a Weekly checkpoint can claim the full cadence contract.
