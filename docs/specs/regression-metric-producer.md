# Strict redacted regression-metrics publisher (#1287)

**Status: staging contract only — not a live Nightly producer.** The existing
`scripts/ci_regression_actions.py` authenticates/imports GitHub Actions ZIPs.
This paired tool prepares the narrow upload directory **from a runner-produced,
complete** `run.json`; it cannot fabricate any successful measurements,
invoke models, or prove that a genuine runner has been executed.

From a trusted main Nightly job *after* a real scenario runner has written a
complete `run.json` with three completed PASS repeats per active case:

```bash
python scripts/ci_regression_publish.py \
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
cannot hide a failed scenario, an empty/incomplete scenario case list, or a failed
active case: the publisher refuses the entire run rather than uploading only
the passing subset. The current scenario result contract has no authoritative
"skipped scenario" representation; a non-PASS scenario is rejected until the
runner defines an explicit, verifiable not-applicable state (OpenCode F6). Non-active cases
remain excluded from baseline history. It validates
numeric values and record identity with the same `extract()` as the
historical comparator. It refuses an existing output directory, writes only into a fresh private
`.regression-stage-*` sibling directory, and atomically renames that entire
complete `records/` tree into the requested output path **only on success**.
A failed stage is BLOCKED and must **never** be uploaded; it removes its
temporary tree (or raises a cleanup diagnostic). A process crash can leave
an untrusted hidden staging directory requiring operator inspection, but
cannot publish a partial output directory itself. The source `run.json`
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

If temporary staging cleanup also fails, the CLI emits a separate `BLOCKED cleanup:`
line identifying the hidden directory to inspect; this never permits upload.
An additional offline negative checks that a partially populated green run with
an empty scenario cannot publish any records. These checks are not real-run evidence.
