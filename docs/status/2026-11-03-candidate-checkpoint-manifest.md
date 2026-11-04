- 2026-11-03 — **A frozen biweekly candidate now carries the same durable checkpoint manifest as a
  Weekly checkpoint, and the stable tag is refused without it (#2100)**: Actions artifacts live
  30 days, so a candidate's matrix receipts, manual sign-offs and the Nightly behind them cannot
  re-verify a rollback point months later. `scripts/ci_release prepare` now publishes
  `biweekly-candidate-YYYY-MM-DD.json` before it opens the release PR, built from sources the tag
  and the Actions API already authenticate: the canonical freeze annotation (cutoff and the seven
  pinned inputs), the release evidence the gate just accepted (its single `artifact_sha256` and
  the owner's signed backend/model), and the `environment_digest` of the proving Nightly's
  `preflight-<run>-<attempt>` artifact, checked against the digest GitHub reported for it. The
  tree comes from `GET /git/trees/<sha>` (#518), so the lane still runs no git. `prepare` opens no
  release PR when the manifest cannot be built and names the reason on the owed issue;
  `scripts.ci_release publish` re-verifies the published manifest offline against the tag's own
  tree before it tags, so a `BLOCKED` (missing, expired, unauthenticated) or `STALE` checkpoint
  refuses the release. `scripts.ci_release_evidence` now hands back the trusted run identity of
  every accepted artifact (`provenance_sink`), and `scripts/ci_checkpoint_manifest.publish_receipt`
  is the shared attach-and-record path for both tiers. The release fetch step grew to seventeen
  modules (the closure test walks it) and its timeout to 20 minutes, and the nightly tag job's
  fetch to fifteen modules and 18 minutes, because both entry points now import the publisher
  and the verifier. Nothing was tagged, no candidate was frozen and no release was authorized by
  this change.
