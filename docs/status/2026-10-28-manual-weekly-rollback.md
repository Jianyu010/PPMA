- 2026-10-28 — **Manual Weekly rollback is separate from automated PASS (#1893)**: Testers can
  pull a main-ancestor SHA, run local checks and post a redacted receipt to #1893. The owner may
  then dispatch an attestation-only workflow to create a create-only annotated
  `weekly-manual-YYYY-MM-DD-<sha12>` rollback tag, including explicit `OVERRULE` provenance.
  This cannot create `weekly-YYYY-MM-DD`, advance candidates, release or alter `merge-gate`.
