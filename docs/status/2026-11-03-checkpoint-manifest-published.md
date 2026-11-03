- 2026-11-03 — **Weekly checkpoints publish a durable, offline-verifiable manifest (#2100)**: The
  checkpoint observer now turns a fully authenticated Weekly PASS into the manifest
  `scripts/ci_checkpoint.py` verifies offline — the version, the case-tree, lock and fixture
  digests, the backend/model/judge and runner-environment pins, the three authenticated artifact
  digests and the run provenance. It builds the manifest from the checkpoint tag's own tree, read
  through the GitHub REST API (`/git/trees`, #518) rather than by a clone, so nothing is checked
  out or executed, refuses to publish a manifest that does not verify, attaches `<tag>.json` to
  the GitHub Release for the tag with
  `make_latest: false`, and records `manifest-sha256` once on #1370, repinning that comment if a
  rerun replaces the asset. The weekly receipt now pins the model the lane resolved (an unset
  `vars.SOAK_MODEL` becomes the default model, so the receipt cannot record an empty one). The
  decision receipt gained `version`, `backend`, `model`, `judge`, `artifact_sha256` and
  `source_completed_at`, and the `cadence-evidence.yml` weekly receipt now carries the resolved
  candidate version and model. This release asset is the only publication: the release path still
  ignores the verifier and no manifest exists until the next Weekly PASS runs this code.

- 2026-11-03 — **Checkpoint tree digests come from the API, and the fixture pin now covers
  fixtures (#2100)**: Two defects in that publisher. The publish step fetched the checkpoint tag
  into a scratch repository, but the ppma-gate runners cannot reach github.com for git (#518), so
  the step could not have worked where it runs; `scripts.ci_checkpoint.api_tree` now reads the same
  tree through `GET /git/trees/<sha>?recursive=1` (refusing a truncated listing), and the workflow
  runs no git at all. Separately, `tests/scenarios/**/fixtures` was handed to `git ls-tree`, which
  expands no wildcard and printed nothing — the fixtures pin was `sha256("")` on every manifest.
  `tree_digest` now lists the whole tree and applies the checkpoint's own pathspecs (a plain path,
  or `<head>/**/<tail>` with `**` covering zero or more components; anything else is refused), and
  both tree readers share that selection. Tests compare the API reader with a real clone for the
  case tree, the lock and the fixtures; no manifest has been published yet, so no digest moved.
