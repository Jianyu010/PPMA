# Strict redacted regression-metrics producer and publisher (#1287)

**Status: offline producer and publisher — not wired into a live Nightly.** The
existing `scripts/ci_regression_actions.py` authenticates/imports GitHub Actions
ZIPs. The paired publisher prepares the narrow upload directory **from a
runner-produced, complete** `run.json`, and the producer builds that file from
trusted scenario reports; neither can fabricate a successful measurement,
invoke models, or prove that a genuine runner has been executed.

## The envelope producer

`scripts/ci_regression_producer.py` writes the `run.json` the publisher needs,
because the scenario runner writes a different report (`scenario-execution.json`)
and the trusted vote layer (`tests/scenarios/report.py::render_scenario`)
renders one report per scenario. Given one or more rendered reports plus the
trusted run identity, it joins them into the single envelope and refuses every
input that cannot be baseline evidence: a nightly cadence (one planned repeat),
an SHA or Actions run/attempt mismatch, a non-PASS scenario or active case, an
active case without exactly three contiguous green repeats, **any physical
retry row** (until independently authenticated retry-inclusive cost and token
accounting is available), a provider token count the runner never observed (it stays
absent instead of becoming a zero), `cost_usd` without a cost-model revision, an
environment fingerprint with an unexpected key, and a case pin that disagrees
with its scenario report. A validated probation, quarantined or retired case is
omitted from the envelope instead of being written with no attempts, and a run
that would exceed the publisher's 256-record cap is refused. It projects only
allowlisted fields, so a private prompt or transcript in an input report cannot
reach the output, and it runs the publisher's own `extract()` before writing: a
successful exit means the publisher accepts the file. It cannot prove a genuine
runner ran or that the provider reported the tokens. A retry is not a fourth
statistical sample, but it is a real physical attempt: the old producer silently
discarded retry=1 rows and could publish a deceptively cheap green cohort. It
now refuses the entire run, including a retry that reports PASS, until #2052's
trusted ledger can account for every retry/failure/repair attempt without
changing the three-repeat sample count. Non-integer retry markers (including
bools and floats) are also refused. This check runs on **all case rows**, including
probation, quarantined and retired cases before they are excluded from the
baseline; otherwise an excluded case's paid retry could be silently omitted.
Non-active cases with zero attempts remain excluded without inventing usage. This is an offline refusal mechanism, not
real physical cost evidence or a new release gate.

The producer publishes `run.json` **atomically and create-only**: it writes a
private, randomly named sibling `.run.json.*.tmp`, flushes and fsyncs the
complete JSON, then uses a same-filesystem hard link to create the final name
only if it does not exist. It never renames over an existing output. A
SIGKILL, power interruption or uncaught exception during serialization cannot
expose a truncated `run.json`; a retry can create a fresh temporary file and
publish normally. A kill before the link can leave a hidden temporary file;
this is **not** evidence and must never be uploaded. Quarantine/remove such
stale files only after checking no producer is still running. **Orphan
retention/automatic bounded cleanup is still unresolved (OpenCode #1804 F3)**;
retries do not delete other live writers' staging files. The complete,
allowlisted JSON is chmod 0644 before its final hard link, so a different UID
can read it where the directory permits. If chmod fails, no final file is
published. If unlinking a staging file fails, the CLI emits a bounded WARNING
without hiding an earlier write failure or misreporting a successfully linked
final file as BLOCKED; the leftover temp is not evidence and must not be
included in artifact uploads. A filesystem without atomic hard-link support
returns BLOCKED rather than falling back to an unsafe overwrite or partial
direct write. Offline tests cover an actual killed child, a retry with an
orphan temporary file, a racing writer, interrupted serialization, injected
cleanup/chmod failures and published mode. This is not proof of a genuine
runner or durable storage across a whole-machine power loss.

## Publisher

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
