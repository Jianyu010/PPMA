- 2026-10-30 — **A Weekly checkpoint and a biweekly candidate now publish a manifest that outlives
  their artifacts (#2100)**: Actions artifacts expire after 30 days, so a rollback point or a
  frozen candidate could not be re-verified months later — the tag and its SHA were all that
  remained. `scripts/ci_checkpoint.py` records what a checkpoint rested on, in one JSON document:
  the commit, version, the digests of the case tree, the dependency lock and the fixtures, the
  backend/model/judge pins, the runner-environment digest, the artifact digests and the aggregate
  verdict, plus the run identity the Actions API authenticated. Its digest covers the canonical
  JSON of every other field and is pinned in the tag annotation as `manifest-sha256:`, so a tag
  alone names the document it was made from. `python -m scripts.ci_checkpoint verify <tag>`
  recomputes every digest from the tag's own tree, offline and read-only, and answers `VERIFIED`,
  `STALE` (another SHA, or the manifest, case tree, lock or fixtures changed under it) or `BLOCKED`
  (missing tag, missing manifest — a distinct answer — a malformed manifest, an artifact whose
  provenance was never authenticated, a non-PASS checkpoint, or an expired window, naming the tier
  and the end date). The retention tiers are now explicit in the standard (§8.4, §13) and in the
  workflows: nightly artifacts stay at 30 days, the Weekly receipt, the Weekly checkpoint decision,
  the biweekly candidate decision and the candidate-input observation to 365. The verifier writes
  nothing, creates no ref, and the release path is unchanged until #1283's policy approval.
