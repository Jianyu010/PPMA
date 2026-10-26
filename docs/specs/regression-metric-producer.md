# Strict redacted regression-metrics publisher (#1287)

**Status: staging contract only — not a live Nightly producer.** The existing
`scripts/ci_regression_actions.py` authenticates/imports GitHub Actions ZIPs.
This paired tool prepares the narrow upload directory **from a runner-produced,
complete** `run.json`; it cannot fabricate any successful measurements,
invoke models, or prove that a genuine runner has been executed.

From a trusted main Nightly job *after* a real scenario runner has written a
complete `run.json` with three completed PASS repeats per active case:

```bash
uv run --locked python -m scripts.ci_regression_publish \
  --run /private/runner/run.json \
  --out "$RUNNER_TEMP/regression-publish" \
  --expected-sha "$GITHUB_SHA" \
  --actions-run-id "$GITHUB_RUN_ID" \
  --attempt "$GITHUB_RUN_ATTEMPT"
```

The command requires the source `run_id` to equal
`actions-<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>`, the exact 40-character
SHA, PASS verdict, one or more valid active cases, exactly three green
contiguous repeats, and no more than 256 sanitized records. A top-level PASS
cannot hide a failed scenario, an empty/incomplete scenario case list, a
scenario with no active measured cases, or a failed active case: the publisher refuses the entire run rather than uploading only
the passing subset. The current scenario result contract has no authoritative
"skipped scenario" representation; a non-PASS scenario is rejected until the
runner defines an explicit, verifiable not-applicable state (OpenCode F6). Non-active cases
remain excluded from baseline history. It validates
numeric values and record identity with the same `extract()` as the
historical comparator. It refuses an existing output directory, writes only into a fresh private
`.regression-stage-*` sibling directory, then atomically reserves the final
output with exclusive `mkdir` (not an overwriting directory rename). The
complete `records/` directory moves into the reserved output while a
`.publish-incomplete` marker exists; the marker is removed only after the
temporary directory is cleaned. A failed stage is BLOCKED and must **never**
be uploaded; it attempts to remove both reserved output and temporary tree
(or raises a cleanup diagnostic). A process crash may leave an incomplete
output directory or a hidden staging directory requiring quarantine. Only
a successful CLI exit and READY_FOR_UPLOAD authorize an upload. The source `run.json`
is never copied into the output. Identity names are checked as full SHA-256
hex components before any record path is opened.

Only `records/<identity>.json` from the resulting directory are uploadable,
never the original `run.json`, prompts, cassettes, model transcript or
debug logs. In the future trusted Nightly workflow, upload the directory
itself with `actions/upload-artifact`, name exactly
`regression-metrics-<GITHUB_RUN_ID>-<GITHUB_RUN_ATTEMPT>` and
`retention-days: 30`; upload only on successful staging. The **trusted
workflow and source runner do not yet call this tool**. Any upload must be
bound to the tested SHA, checked by the existing authenticated consumer, and
retained/retrievable across runners. A content hash alone does not authenticate
the runner or its data. Failed, missing, redacted-away, or less-than-three-repeat
evidence must produce BLOCKED/NO_BASELINE, not a fabricated PASS.

This script requires no GitHub token and performs no network or model calls;
PR CI exercises only synthetic and negative fixtures. The real scenario
runner, long-session CPU/RSS, five green comparable historical Actions runs,
a one-command verified candidate report, #1288 actual platform E2E/manual
sign-off and #1283 owner-approved release policy remain open. No release or
PR merge gate is changed by this incremental producer staging support.

An ordinary write/rename OSError emits a bounded errno and system error description
without including the source or destination path, so a full disk and permission
failure can be distinguished without leaking private runner filenames. The exclusive final-directory reservation prevents the POSIX
empty-directory rename replacement race (OpenCode F11). Stage under a private
runner directory; the design does not promise safety against a malicious
same-user process modifying an already-reserved directory.

If temporary staging cleanup also fails, the CLI emits a separate `BLOCKED cleanup:`
line identifying the hidden directory to inspect; this never permits upload.
An additional offline negative checks that a partially populated green run with
an empty scenario cannot publish any records. These checks are not real-run evidence.
