- 2026-11-03 — **Weekly checkpoints publish a durable, offline-verifiable manifest (#2100)**: The
  checkpoint observer now turns a fully authenticated Weekly PASS into the manifest
  `scripts/ci_checkpoint.py` verifies offline — the version, the case-tree, lock and fixture
  digests, the backend/model/judge and runner-environment pins, the three authenticated artifact
  digests and the run provenance. It builds the manifest from the checkpoint tag's own tree in a
  scratch repository (the tag is fetched, never checked out or executed), refuses to publish a
  manifest that does not verify, attaches `<tag>.json` to the GitHub Release for the tag with
  `make_latest: false`, and records `manifest-sha256` once on #1370, repinning that comment if a
  rerun replaces the asset. The weekly receipt now pins the model the lane resolved (an unset
  `vars.SOAK_MODEL` becomes the default model, so the receipt cannot record an empty one). The
  decision receipt gained `version`, `backend`, `model`, `judge`, `artifact_sha256` and
  `source_completed_at`, and the `cadence-evidence.yml` weekly receipt now carries the resolved
  candidate version and model. This release asset is the only publication: the release path still
  ignores the verifier and no manifest exists until the next Weekly PASS runs this code.
