# Authenticated cross-run regression metrics import (incremental #1287)

**Status: consumer only, report-only.** The existing portable comparator is
`scripts/ci_regression_metrics.py`. This adapter imports its allowlisted
`records/*.json` from a **verified GitHub Actions artifact**; it does not
produce a real scenario `run.json`, run a model, establish a durable store,
approve #1283 policy, or change any release or merge gate.

## Publisher contract (future runner integration)

A trusted, completed **main Nightly** (`.github/workflows/nightly.yml`,
`schedule` or `workflow_dispatch`) must produce a scenario `run.json` whose
`run_id` is exactly `actions-<run_id>-<run_attempt>`. It must derive `sha`
from the tested workflow commit and call `ci_regression_metrics.py ingest`
against that exact SHA. Publish **only** the sanitized `records/<identity>.json`
files as `regression-metrics-<run_id>-<run_attempt>` using
`actions/upload-artifact`, with explicit retention (initial proposal: 30 days).
Do not upload raw `run.json`, user prompts, model transcripts, cassettes, or
logs into this artifact. The uploader is **not** implemented by this change:
a passing offline fixture is not evidence that a real Nightly published metrics.

The collector accepts only authenticated Actions run metadata and the artifact
listing, including an unexpired ZIP SHA-256 digest and matching workflow
run/SHA/attempt. It downloads via the same bounded HTTPS redirect-safe helper
used by #1284, checks the latest attempt before and after publishing, then
validates *all* ZIP members and their semantic metric envelopes before any
history write. Unexpected files, symlinks, traversal, duplicate members,
invalid numeric values, private fields, changed SHA/run identity, and digest
mismatches fail closed. A second runner importing the same record is idempotent;
a conflicting identity cannot overwrite existing evidence. Importers sharing the same portable history serialize collision preflight,
publication, final rerun check and rollback via an atomic directory lock
(`.import-lock`, bounded wait). Before writing, an `.import-incomplete` marker
is created; it is removed only after a successful import or complete rollback.
The baseline reader rejects any history retaining this marker. Rollback attempts
*every* newly inserted file even when an unlink fails; on incomplete cleanup it
leaves the marker and reports `BLOCKED`, preserving the original failure as its
exception cause. Pre-existing duplicate records are never rolled back. Missing
credentials return a bounded `BLOCKED` error instead of an uncaught traceback.

**Recovery:** If `.import-incomplete` remains, stop all writers, inspect the
history and the source run/attempt, quarantine any partial records and audit the
remediation before removing the marker. An abandoned `.import-lock` (e.g., killed
process) also blocks importers: verify no writer is alive and inspect the
history/marker before removing that lock directory. Never automatically clear
an abandoned lock or a quarantine marker. These measures fail closed for normal
imports and baseline reads but are **not transactional snapshot isolation**:
external readers that do not use the baseline reader, direct `ingest` writers,
filesystem tampering and a rerun beginning after the final API check still need
operational controls. Do not use this incremental importer as a stable-release
gate. The content digest is not a cryptographic attestation by itself; **the
authenticated Actions origin and trusted workflow publisher are necessary**.

## One-run import (only after the trusted producer exists)

From a trusted checkout, with a read-only Actions token:

```bash
GITHUB_REPOSITORY=Jianyu010/PPMA GITHUB_TOKEN=... \
python scripts/ci_regression_actions.py \
  --run-id 123456789 --expected-sha FULL_40_CHARACTER_SHA \
  --history /path/to/exported-metrics
```

The command emits only a redacted `PASS` JSON summary or a `BLOCKED`
error. It never tags, merges, or changes release eligibility. The history path
is explicitly portable, not runner-local `$HOME`. A separate trusted cadence
job must enumerate retained runs, call this importer, export durable copies
**before** artifact expiry, and then invoke the existing `compare` command.
Do not silently treat missing or expired history as PASS: it must produce
`NO_BASELINE`/BLOCKED. Only identical case hashes, backend/model, judge,
environment and cost revisions are comparable.

## Offline coverage and remaining release acceptance

`tests/ci/test_ci_regression_actions.py` exercises two-runner dedupe, five
synthetic comparable runs, wrong workflow/SHA/origin, expiry, wrong digest,
missing/ambiguous artifacts, hostile ZIP members, forged history, run-ID
mismatch, write rollback, a late concurrent rerun, concurrent importers,
failed rollback quarantine, marker refusal and missing CLI credentials.
**All fixtures are synthetic** and involve
no real model calls or live Actions network access.

#1287 stays **Open** until a real runner emits complete three-repeat
`run.json` and long-session RSS/CPU evidence, the trusted publisher and
cross-run retrieval/retention run on real Actions, the candidate's one-command
five-green baseline report is reproducible, #1288 E2E/manual matrix is proved,
and #1283 explicitly approves any objective release-blocking policy.
Until then ±5%/>20% remain **advisory**, and #594 soft LLM findings are
separate from deterministic measured breaches.
