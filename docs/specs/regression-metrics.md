# Cross-run release metric baselines (#1287)

**Policy updated 2026-10-29 (#2038):** standard §4.1 and regression-scenarios §17 require a
best-verified historical acceptance reference. The recent-five-run median remains a diagnostic
trend. ADR-0021 Amendment 20 records the owner's approval. Implementation is split into trusted
measurement/durable history (#2052), confirmed global-best comparison (#2053) and benchmark/gate
integration (#2054). These per-task gates are not enabled by this documentation change; existing
#1557 soak guards remain in force.

The sections below describe the **existing rolling comparator and observation implementation**,
including historical outstanding work. They must not be read as approval to keep accepting
cumulative drift. A legacy advisory OK, partial observation or synthetic fixture is not full
performance PASS. Each new implementation PR updates its section with actual evidence.

The target reference algorithm is the standard's single source of truth: bootstrap from five
complete comparable three-repeat cohorts plus independent confirmation, use conservative pairs,
confirm improvements separately, never relax a reference after an accepted fluctuation, retain
authenticated history beyond artifact expiry and require paired bridges across changed keys.
All attempts remain in total-cost/reliability accounting. Missing usage/history is unknown or
NO_BASELINE; it cannot establish a best or authorize full cadence assurance. Zero/signed references
use calibrated absolute bounds. See the catalogue §8 for workloads and implementation owners.

## Per-attempt observed inference counters (2026-10-29)

The Weekly runner now projects a bounded numeric `observed_inference` block
from each isolated attempt's `status.json.inference.live`, when the source
contains complete integer `calls`, `input_tokens`, and `output_tokens`.
It never copies a status payload, provider URL, prompt, or transcript.
Missing/invalid counters omit the block rather than turning unknown values
into zero. Cache read/write tokens are nullable unless the corresponding
`cache_unreported` count is explicitly zero; cost is nullable unless every
active service class reports a finite cost. The source is labeled
`status_inference_live` and is **an observation, not authenticated proof**.

The observed model-call counter is not automatically interchangeable with
the cap's sent-call count or the provider's physical-request billing. In
particular, a non-null cost is not yet a pinned price-table revision.
The existing `scenario-execution.json` remains `BLOCKED` for promotion.
A trusted per-attempt join still has to verify the original attempt directory,
D9 and case invariants, budget, model/fixture/runner pins, repeat identity and
cost-model revision before `vote.Attempt` and `render_scenario` may produce
a publisher-eligible `run.json`. No `regression-metrics-*` upload or
five-run baseline is claimed by this incremental observation.

## Current real-run measurement boundary (2026-10-26)

The Weekly scenario executor (`tests/scenarios/runner.py`) now writes
`wall_seconds` on **each actually attempted case**, measured by the parent
with `time.monotonic_ns()` immediately before process spawn through the
initial child wait or timeout. It excludes temporary-directory/input-output
file operations, evidence parsing, and timeout cleanup/reaping. No
`wall_seconds` is invented if process spawn fails or the wait is interrupted
before a valid duration can be returned. This elapsed duration is not accepted
from an entrypoint's returned JSON; completed and timed-out child attempts
retain the parent measurement when the parent can finish recording.
The redacted `scenario-execution.json` names
`wall_measurement_source: parent_monotonic_ns`. A hard-killed parent retains
its earlier atomic BLOCKED/inflight receipt, **not** a fictitious duration.

On a **completed direct Linux child**, the parent uses the kernel's
`wait4(pid, WNOHANG)` result to report `cpu_active_seconds` (user + system
CPU seconds) and `peak_rss_bytes` (Linux peak KiB converted to bytes).
These counters can **include descendants that the direct child waited for**:
`ru_maxrss` is a peak, not the sum of all descendants' resident memory.
Unwaited descendants are not reliably included. Each measured case labels
this `resource_measurement_source: linux_wait4_child_waited_descendants`;
failed child exits may still have numeric observations. The child cannot
set these values via its assertion JSON. Timeouts, unsupported OSes and
unavailable accounting leave them **absent**, not zero. These counters do
not measure session-wide memory growth and are not calibrated resource gates. In particular, `rss_growth_bytes` and
`cpu_idle_seconds` remain unavailable. The new offline tests exercise
physical child execution, status reaping and timeout refusal without paid
model calls. On supported Linux kernels, pidfd readiness avoids 10 ms polling
quantization; fallback kernels retain bounded polling. The wait4 call and
Popen return-code update share Popen's waitpid lock, and a final nonblocking
reap avoids falsely timing out a child exiting at the deadline.


These are **parent-measured wall time and Linux wait4 child/waited-descendant CPU/RSS observations only**,
not the v1 baseline `run.json`: the Weekly receipt still lacks authenticated
provider input/output/cache tokens, provider first-token timing, calibrated
accuracy, long-session RSS growth, CPU idle and cost settlement. The optional
wait4 counters may include descendants reaped by the child and are not calibrated release gates. `OBSERVED_PASS` is not a trusted green run, and neither the
publisher nor the five-run comparator should import these receipts as PASS.
The earlier `linux_wait4_direct_child` source label is inaccurate. Any future
resource baseline producer must pin the measurement-source revision in its
comparability key and reject mixed old/new labels as `NO_BASELINE` (or
`BLOCKED` if provenance is missing), never silently compare their CPU/RSS.
The current Weekly observation is **not** eligible for a v1 green baseline.
A complete v1 producer must bind all required measurements to exact Actions
run/attempt, candidate SHA, case/fixture hash, pinned backend/model and a
verified three-repeat PASS before publication. Missing metrics or unavailable
real execution remains BLOCKED/NO_BASELINE, never inferred from zero or fake
test fixtures. This observation change enables no per-task gate; #2052–#2054 implement the accepted policy.

## Evidence contract, version 1

`scripts/ci_regression_producer.py` assembles this envelope from the trusted per-scenario
reports (`tests/scenarios/report.py::render_scenario`), projecting only the fields below and
refusing a nightly cadence, a foreign SHA or Actions run, a non-green scenario or active case,
a repeat set that is not exactly 1–3, and a required metric the runner never observed. The
sandboxed `scenario-execution.json` is not this envelope and is never imported as one.

Until #2052 provides an authenticated all-attempt ledger, the producer refuses any
physical attempt from a probation, quarantined or retired case, including a first
attempt with `retry=0` and `PASS`. Those cases are excluded from the published
`run.json`; silently dropping their paid usage would understate run-wide tokens
and cost even when all active cases pass. A non-active case with no attempts may
still be excluded. This is fail-closed accounting, **not** a trusted physical
ledger or authorization to publish a complete performance baseline.

`scripts/ci_regression_metrics.py` consumes the scenario runner's `run.json`. The runner should
write `schema_version: 1`, the full 40-character lowercase `sha`, `run_id`, UTC `started_at` and
`finished_at`, `platform`, `backend`, `agent`, `model`, `judge: {model, rubric_version}` (values
may be null), and `environment: {id, os_version, architecture, runner_class}`. The environment ID
denotes a **comparable runner image/profile**, not a unique physical machine; the other three
environment fields are also in the baseline key to guard against an ID not being updated. An
optional `cost_model: {revision}` names the price table whenever a repeat reports cost.

Each `scenarios[]` element names `id`, `verdict` and `cases[]`. Each case names `id`,
`case_hash` (64-character SHA-256 from #1285), `status`, `verdict` and nonempty `attempts[]`.
Each passing attempt has a 1-based `repeat`, `verdict: PASS` and `metrics` with these units:

| Metric | Unit | Required? |
|---|---|---|
| `model_calls` | count | yes |
| `input_tokens`, `output_tokens` | provider-reported count | yes |
| `wall_seconds` | case wall time | yes |
| `cache_read_tokens`, `cache_write_tokens` | provider-reported count | nullable |
| `cost_usd` | USD, revision of price table required when known | nullable |
| `capture_seconds`, `first_token_seconds`, `complete_seconds` | seconds | nullable |
| `accuracy_score` | 0–1 pinned-judge score | nullable |
| `peak_rss_bytes`, `rss_growth_bytes` | bytes, signed for growth | nullable |
| `cpu_active_seconds`, `cpu_idle_seconds` | seconds | nullable |

The four required names are reused from `tests/soak/metrics.py` wherever possible; additional
measurements are nullable until the runner instruments them. Do not compute total tokens by
adding cache-read to input tokens: provider input totals may already include cache hits. Unknown
cost is **null**, not zero; non-finite, negative (except signed RSS growth), booleans masquerading
as numbers and incomplete repeats are rejected. **Finite input is not sufficient to guarantee
finite derived values:** even-repeat medians use overflow-safe averaging without rounding
subnormal pairs down to zero; a delta, percentage or
MAD that cannot be represented as a finite number returns a bounded evidence error instead of
emitting Infinity/NaN or a corrupted JSON report. Synthetic offline negatives exercise all
three overflow paths; no live model traffic is needed.

The runner's `case_hash` must change when a case's semantic YAML, scenario goal/invariants or
fixtures change (#1295), but need not change for an owner/title/status edit. The comparator does
not compute hashes from raw fixtures; it requires and checks the upstream hash's shape.

## Use (offline, zero paid calls)

```bash
# From the repository root, with a completed scenario run.json and a trusted tested commit SHA:
python scripts/ci_regression_metrics.py ingest --history exported-metrics \
  --run artifacts/run.json --expected-sha FULL_40_CHARACTER_SHA

# Combine downloaded artifacts in the same history directory; duplicates are idempotent.
# On a later candidate, compare one case to its five preceding eligible runs:
python scripts/ci_regression_metrics.py compare --history exported-metrics \
  --run candidate/run.json --expected-sha FULL_40_CHARACTER_SHA \
  --case core-confidence/respond-once \
  --out candidate/baseline-report.json --markdown-out candidate/baseline-summary.md

# Never delete history to "fix" a baseline. A maintainer records why it starts anew:
python scripts/ci_regression_metrics.py reset --history exported-metrics \
  --run candidate/run.json --expected-sha FULL_40_CHARACTER_SHA \
  --case core-confidence/respond-once --actor maintainer \
  --reason "runner image and cost model recalibrated" \
  --old-bound 105.0 --new-bound 210.0 --changed-scope "runner-recalibration"
```

The eight standard identity dimensions are case ID/hash, platform, backend, agent, model and
judge model/rubric; the tool *also* pins image/environment and cost-model revisions. Green `run`
and scenario and case verdicts are mandatory; only `active` cases train baselines. For each
distinct run the tool first finds the median of its completed repeats, then takes the **last five
earlier green eligible run medians**. Fewer than five is `NO_BASELINE`, not `PASS`. The candidate
median of three repeats is compared to the median of those five, with signed deltas, percent,
range, median absolute deviation (MAD), sample count, and a compact Markdown report. An ordinary
nightly case's single repeat is retained as evidence but **cannot enter the five-run performance
baseline or be used as a comparison candidate**; only a case validly bound to the reviewed nightly
performance pack (standard §4.1, regression-scenarios §17.3) that completed exactly three
first-attempt, quality-qualified repeats can. An absent binding, or any bound case that is not
nightly, does not apply to the pinned main row, does not declare `repeats: 3`, declares no
performance metric, or is retired, yields no valid pack: no nightly case can train these
references and required performance stays NO_BASELINE/BLOCKED. Both historical and candidate
measurements require exactly three completed repeats, and a retried repeat or retried attempt
never seeds a baseline. Failed/stale/probation/incomplete evidence never seeds the baseline.

The proposed 5% boundary is strict (`>5%`); `>20%` gives `CRITICAL` for calibrated metrics.
Upward token/cost/latency moves and downward accuracy moves warn. **Downward token movement also
warns**, because it can mean a truncated answer. Improved latency/accuracy do not warn.

A metric is not judged by a bar it cannot clear. A latency metric whose historical MAD exceeds
5% of its median is compared against a threshold tuned from that variance — three median absolute
deviations, never below 5% and capped at 100% so the persisted tolerance stays within the
reference validators' `0 ≤ tolerance ≤ 1` — and the report records it as `threshold_percent`. A resource counter
is compared against a limit calibrated from its own baseline, `median + 3 × MAD`, recorded as
`limit`; exceeding either is `WARN`, and `>20%` past the tuned bar is `CRITICAL`. Both are
derived from the five green runs themselves, so a new baseline recalibrates them. All statuses
are informational in this legacy comparator: #2052–#2054 implement the accepted
#2038 policy before these per-task reports may decide promotion.
LLM-generated soft findings from #594 are not deterministic metric breaches.

Each JSON report therefore declares `basis: deterministic_measurement`, and the Markdown summary
prints the same sentence: every number comes from the exported run's numeric allowlist, while a
#594 finding is an issue written from log prose with no field to enter a record or a report. The
distinction is structural, not editorial — an offline test feeds findings at run, scenario, case
and attempt level and requires the extracted records to stay byte-identical.

## Per-scenario trend (advisory)

`compare --scenario` reports every case of one scenario from one candidate run together, so a
release review reads the scenario instead of one case at a time:

```bash
python scripts/ci_regression_metrics.py compare --history exported-metrics \
  --run candidate/run.json --expected-sha FULL_40_CHARACTER_SHA \
  --scenario core-confidence \
  --out candidate/scenario-trend.json --markdown-out candidate/scenario-trend.md
```

Each case is still compared only to its **own** five earlier runs: cases of one scenario use
different fixtures, so pooling their medians would compare unlike measurements. The scenario
comparison takes one lock-protected snapshot of validated records **and** audited reset markers
for all cases before computing any deltas. Concurrent imports or baseline resets therefore
cannot mix pre-change and post-change histories within one scenario report. Standalone case
comparisons use the same snapshot path; resets serialize with imports and readers. This
rejects symlinked history roots and `records/` or `resets/` subdirectories on both
POSIX shared-lock reads and portable-lock writes, so comparison never intentionally follows
an external metrics directory. It guarantees a consistent view of cooperating history writers,
not provenance for untrusted external artifacts or protection against non-cooperating
filesystem mutations. The report carries
the candidate SHA and run once, each case's identity (`case_id`, fixture `case_hash`,
`cost_model_revision`), its own `baseline_count`/five, and only its flagged deltas. The Markdown is
a case table followed by a WARN/CRITICAL delta table; only metrics that lack a baseline are
listed once under `Not judged:` rather than shown as if judged.

The scenario state summarises its cases with this precedence: `NO_BASELINE` when no case has five
earlier runs, `INCOMPLETE` when at least one does and another does not, otherwise the worst metric
state in `CRITICAL` > `WARN` > `NOISY` (`NOISY` only in reports written before #1287 item 11
tuned latency thresholds), and `OK` when none reached one. `OK` therefore means only "no case
crossed an advisory bar"; the report repeats `ADVISORY: #1283 has not authorized a release-blocking metric gate` and no
scenario state changes an exit code. `--case` and `--scenario` are mutually exclusive, and a run
that contains no case of the named scenario is an evidence error (exit 2), not an empty `OK`.

`reset` stays one case at a time and refuses `--scenario`: a reinitialization names the exact case
whose baseline starts anew, with actor and specific reason, so the audit shows which comparisons
were re-based and why. Re-basing a whole scenario means one audited reset per case.

## Portable history, provenance and retention

An ingest writes only numeric, allowlisted `records/<identity-digest>.json` under the explicit
`--history` directory, independent of runner-local `$HOME`. These records contain no raw
prompts, ledger, answers, logs or image paths; identifiers are length-/character-allowlisted,
and common provider tokens (including AWS, Slack and JWT shapes) are rejected before publishing.
Imported portable history records are validated again on read: only the exact schema fields
are accepted, all baseline identifiers are checked, each stored sample is finite and within
its metric range, and each median must be reproducible from its declared repeat samples.
The enclosing artifact also has an exact three-field schema; ingestion and replay share the
same maximum of 1000 repeats (three for baseline eligibility), so a writer cannot create a
history record that the reader rejects solely for its repeat count.
This fails closed even when an altered file has had its own self-reported SHA-256 recomputed;
it does **not** establish who published the file.
The common-token matcher checks realistic lengths, including tokens attached directly to a
word prefix; long hyphenated `task-model-2026-10-24-experimental-v2`-style identifiers
remain valid. Key-like `sk-` tails without word separators and known scoped prefixes
(`sk-proj-`, `sk-svcacct-`, `sk-admin-`) remain rejected. This is defense in depth,
**not** exhaustive detection of every proprietary credential format;
upstream runners must keep secrets out of identifiers. Each record has a canonical SHA-256 payload
digest and a logical identity; a second runner reimporting the same result gets one logical run,
while conflicting or corrupted copies fail closed. The check detects tampering/corruption **of
stored evidence**, not a malicious author who can forge both content and digest. Production
collectors must additionally verify the GitHub Actions run ID, its trusted `head_sha` and origin
before ingestion; passing `--expected-sha` is mandatory and must come from that trusted source.

For cross-run portability, when #1285 publishes `run.json`, a cadence job should ingest it
against `github.sha`, publish **only** the sanitized `records/*.json` and Markdown/JSON summary as
`regression-metrics-<run-id>-<attempt>` through `actions/upload-artifact`, with a 30-day retention
(reuse #900's synthetic-data artifact policy). The next cadence downloads those matching
artifacts from the Actions API, validates their associated workflow SHA, then combines them into
an explicit artifact history directory. Consumers do not depend on one runner's filesystem.
Do not publish full `run.json` or a cassette merely because this tool is safe: those have their
own synthetic-data classification, and the output of this tool alone is publishable.

History is append-only; `reset` creates an audited reset marker with actor, UTC date, key and
specific reason. The marker filename verifies the canonical payload SHA-256 on read. The
**eligibility cutoff** uses only the reset command's trusted UTC `created_at`, never the
selected runner's potentially far-future or lagging `finished_at`. The latter remains
in `cutoff_at` for audit/backward compatibility, but cannot block future normal-clock runs.
A bounded, integrity-checked snapshot of existing record identities excludes those records
even if their runner clocks were far ahead of the collector. The selected reset candidate's
identity is excluded too, including if its artifact is imported after reset. Old markers without the new snapshot or `cutoff_at` remain readable
with their original UTC `created_at` semantics. Late-imported artifacts that were *not* in the
snapshot still require trusted Actions provenance and release-history aggregation (#1284) before
they can count as definitive cross-run evidence. Old records stay available. Non-finite JSON
exponents are rejected with a bounded evidence error, not a traceback.
The 30-day artifact retention means a durable
cross-run store or export is required before older entries expire; without it a case may correctly
return `NO_BASELINE` until five new green runs accumulate.

## Outstanding for Issue closure

- #1285 must implement the executable runner and emit versioned `run.json` including the
  comparable environment and nullable metrics (with a long-session history case for RSS growth).
- #1284 must publish/retrieve the sanitized portable history with verified Actions provenance,
  retention-aware durable copies and a trend link on each scenario's release report.
- #2038 / ADR-0021 Amendment 20 approve calibrated required bars on every cadence;
  #2052–#2054 must implement trusted global-best evidence and gating. PR CI stays offline.

The standalone negative coverage is `tests/test_ci_regression_metrics.py`. It covers five-run
minimum, three-repeat outliers, thresholds, noise, both token directions, missing/non-finite
usage, model/backend/spec/env mismatches, stale SHA, tampering, run deduplication and no private
prompt leak, reset-marker integrity/time skew and known-record snapshots, non-finite JSON exponents,
common credential
shapes and legitimate `task-model-v2`-style identifiers. It also covers the per-scenario trend:
each case keeps its own baseline, an `INCOMPLETE`/`NO_BASELINE` scenario, refusal of mixed
scenarios/runs/duplicate cases, and the CLI's JSON+Markdown output and selector refusals.

### Trusted Actions lane isolation (advisory)

The standalone Actions importer accepts only the trusted Nightly and Weekly
observation workflows. Its `--workflow` selects the authenticated run path,
and each successful import returns that workflow in the receipt. A persistent
`--history` directory is bound to its **first authenticated workflow** in
`.actions-workflow.json`, published under the same import lock and rollback
marker as the records. Importing another lane into that history is **BLOCKED**;
the comparator has no lane selector, so silently mixing the two would create
a false five-run baseline. Reimporting the same lane is idempotent. An existing
nonempty history without the marker is not silently adopted as trusted Actions
history; start a fresh lane-specific directory and reimport authenticated
artifacts. A mismatched or symlinked marker is rejected. Offline `ingest`
remains a separate diagnostic path and is refused for a lane-bound history;
its records must never be treated as authenticated Actions evidence. This is history isolation, **not** production artifact
publication, durable retention or a best-verified promotion reference.

## Authenticated cross-run one-command report (advisory)

For a **real** main Nightly candidate and up to 64 explicitly selected prior
Nightly Actions run IDs, the following command retrieves all source artifacts
through authenticated GitHub Actions APIs, checks SHA/attempt/ZIP digests and
imports them into a **fresh private temporary history** before comparing. It
never reads a pre-populated local history as proof, and duplicate prior run
IDs cannot inflate the five-green baseline.

```bash
GITHUB_REPOSITORY=Jianyu010/PPMA GITHUB_TOKEN=<read-only-token> \
  uv run --locked python -m scripts.ci_regression_evidence \
  --candidate-run-id <candidate-actions-run-id> \
  --candidate-sha <candidate-full-40-character-main-sha> \
  --prior-run-id <older-run-id-1> --prior-run-id <older-run-id-2> \
  --prior-run-id <older-run-id-3> --prior-run-id <older-run-id-4> \
  --prior-run-id <older-run-id-5> \
  --case core-confidence/respond-once \
  --out report.json --markdown-out summary.md
```

The optional `--discover-prior` mode avoids manually collecting run IDs.
It scans **at most the latest 100** successful main Nightly Actions run
metadata records, queries the exact artifact name for each successful
Nightly, and selects at most 64 newest source run IDs with unexpired
`regression-metrics-<run-id>-<attempt>` artifacts. Source discovery does **not**
exclude runs created after (or at the same time as) the candidate: Actions
reruns retain their original creation time, so only authenticated case
`finished_at` values in the comparator can determine baseline precedence. It then invokes the **same** strict `collect()`
authenticator on each selected source; discovery metadata alone is never
PASS evidence. Missing/expired artifacts are counted and excluded, while
ambiguous, malformed or tampered selected evidence is BLOCKED. The report
records scan/source caps, missing/expired counts and how many potential sources
were created at/after the candidate's original Actions creation time. Exact-name
server-side artifact filtering prevents unrelated artifacts from hiding metric
evidence beyond the first two unfiltered pages. A capped selection can still
omit comparable older runs; it never certifies exhaustive historical coverage.
The report's limits are explicit so a bounded scan cannot
be misrepresented as an exhaustive archive. A capped or sparse window may
correctly return NO_BASELINE; older than 30-day artifacts require a separate
durable authenticated archive, not a local cache substitution.

```bash
GITHUB_REPOSITORY=Jianyu010/PPMA GITHUB_TOKEN=<read-only-token> \
  uv run --locked python -m scripts.ci_regression_evidence \
  --candidate-run-id <candidate-actions-run-id> \
  --candidate-sha <candidate-full-40-character-main-sha> \
  --discover-prior --case core-confidence/respond-once \
  --out discovered-report.json --markdown-out discovered-summary.md
```

`--discover-prior` and explicit `--prior-run-id` cannot be combined.
The source list is authenticated again when records are imported; neither
this command nor the synthetic tests claim that a live producer exists.

The historical SHA comes from the authenticated Actions API, not a local
manifest. The candidate SHA is caller-pinned; all runs must be completed,
successful main Nightlies with a single unexpired
`regression-metrics-<run-id>-<attempt>` artifact and verifiable digest.
Any missing, stale, ambiguous or malformed requested source is **BLOCKED**,
not a fabricated baseline. If fewer than five comparable three-repeat
records remain, the result is **NO_BASELINE**. The JSON report lists source run IDs, attempts, SHAs, artifact SHA-256
digests, case completion timestamps and **the exact five baseline selections**
(rank 1 = newest). Non-comparable or older unselected sources remain visible as
NOT_SELECTED; the candidate is labeled CANDIDATE and never joins its own
baseline. The Markdown report also includes the same authenticated provenance
table, not just aggregate metric deltas. Both remain implementation-**ADVISORY** pending #2052–#2054 under the accepted #2038 policy.

CLI outputs are create-only (no replacement of prior report files). JSON and
Markdown are fully rendered before writing; if report rendering or file
publication fails, newly created output files are removed and the command
returns BLOCKED/exit 2. **Once both report files have been committed, a
closed stdout pipe does not delete valid authenticated evidence**: stdout
echo failure still exits 2 with a bounded diagnostic, but the complete
create-only files remain available for inspection or a separately authorized
upload. The CLI explicitly flushes redirected/buffered stdout inside the guarded
write so a broken pipe cannot fail later at interpreter shutdown with an
unhandled exit 120; closed streams are treated as BLOCKED too. This protects against ordinary partial-report failures, not a power
loss during publication; callers must check the process exit code **and**
artifact completeness before uploading either file.

This does **not** implement the real scenario runner or Nightly upload step:
as of 2026-10-26 the seed cases remain documented/NOT_RUN, so the command
cannot manufacture genuine Actions artifacts. Synthetic offline tests use
fake GitHub responses and never count as acceptance evidence. A real
five-run comparison, CPU/RSS measurement, #1288 physical E2E and #1283
owner-approved policy remain required before #1287 can close.

## History path safety (2026-10-27, #1287)

Portable metric histories reject symlinked or Windows NTFS junction-backed
history roots and `records/` or `resets/` subdirectories. Writers validate
these paths both before and after acquiring the portable directory lock and
POSIX exclusive lock, and reject a history-root identity change while waiting.
The read-only POSIX snapshot path retains its shared lock and validates the
subdirectories before loading. Offline tests exercise junction detection, a
real Windows junction when a Windows runner is available, and deterministic
directory/link swaps during lock acquisition.

These are **fail-closed cooperative-history guards**, not a sandbox against
a malicious same-user process that can replace directories *after* validation.
For stronger hostile-writer isolation, use a protected artifact directory or
descriptor-relative, no-follow file operations. None of this establishes a
real three-repeat Nightly `run.json`, authenticated five-run baseline or
release-blocking performance policy; metrics remain advisory.

## #2054 complete-cadence token pair requirement (2026-11-01)

The report-only `assess_complete_cadence` consumer requires independently
verified **candidate and confirmed best-reference** input/output token metrics
for every mandatory case. Omitting both sides cannot suppress the >20% token-drop
completeness review; missing either side returns `BLOCKED: missing_metric`.
The candidate token projections must also reconcile to its independently
verified physical-attempt totals. Six synthetic missing-pair counterexamples
are in `tests/ci/test_ci_regression_promotion.py`. This is a fail-closed
consumer rule, **not** proof of a real #2052 ledger, #2053 baseline, #2061
benchmark or #1288 physical E2E. `promotion_authorized` stays false and
Nightly/Weekly, Gate Queue, #1557 soak and release tags are unchanged.

## Best-verified historical acceptance baselines (2026-11-03, #2053)

`scripts/ci_regression_metrics.py` enforces non-drifting, best-verified historical acceptance
references per standard §4.1 and ADR-0021 Amendment 20:

1. **Diagnostic trend vs. acceptance reference**: The recent-five-run median is preserved strictly
   as a diagnostic trend (`baseline.spread`). It is never used as the acceptance reference.
   Acceptance decisions compare candidate cohorts against the `best_verified` reference. The
   Markdown reports render the acceptance reference as the baseline the signed Δ/Δ% are computed
   against, with the rolling five-run median alongside as the diagnostic trend. When an inherited
   envelope applies, escalation to `CRITICAL` is measured from the tighter of the metric's own
   calibrated limit and that envelope — never from the looser envelope alone.
2. **Bootstrap and confirmation (5+1 cohorts)**: A baseline bootstraps from five distinct green,
   comparable three-repeat cohorts (`PROVISIONAL`). A sixth independent green cohort confirms the
   quality and establishes the predeclared variability band (`CONFIRMED`).
3. **Conservative pair reduction**: When confirming the initial bootstrap or any later improvement,
   the reference takes the conservative value of the pair:
   - For lower-is-better metrics (`input_tokens`, `output_tokens`, `model_calls`, `wall_seconds`,
     `cost_usd`, `peak_rss_bytes`): `max(cohort_a, cohort_b)`.
   - For higher-is-better metrics (`accuracy_score`): `min(cohort_a, cohort_b)`.
4. **Independent improvement confirmation**: A later run showing improvement over the confirmed
   reference is held provisional. Only an independent subsequent three-repeat cohort confirming the
   gain updates the reference. Single-run lucky low outliers are rejected and cannot ratify a best.
5. **Monotonic update in improving direction**: The reference updates strictly in the improving
   direction (lower for tokens/latency/cost/rss, higher for accuracy). Fluctuations and accepted
   worse observations within tolerance never relax the reference. E.g., reference 100 with 5%
   tolerance accepts candidates 104 and 105, but 109 fails regardless of intervening history.
6. **Pinned noise calibration**: Measured noise calibration (MAD) is pinned upon confirmation;
   noise bands are never widened from subsequent regression observations.
7. **Strata, bridges, and inherited performance envelopes**: Changes in case, model, hardware,
   platform, backend, cost table, judge rubric, or measurement source create separate strata with
   distinct keys. Moving across strata requires a paired bridge (`register_bridge`) on the retained
   workload. Successive bridges carry forward inherited performance envelopes across changes,
   preventing cumulative creep from repeated transitions (e.g. 100 → 104 → 108 or 100 → 200).
   Any regressing or incomparable bridge without explicit owner approval (`approved_by`, `reason`,
   quantified `old_bound`, `replacement_bound`, `changed_scope`, `retained_history`) is `BLOCKED`.
   Bridges normally span commits: the CLI `bridge` action validates `--from-run` against
   `--from-expected-sha` (falling back to `--expected-sha` only when the prior stratum's evidence
   belongs to the same commit).
8. **Owner-approved reset audit**: Explicit maintainer resets record quantified `old_bound`,
   `new_bound`, and `changed_scope` in tamper-evident reset markers, ensuring an append-only,
   auditable lineage.
9. **Zero and signed metric bounds**: Zero reference values use calibrated absolute allowances
   (`zero_allowance`). Signed metrics such as RSS growth (`rss_growth_bytes`) enforce explicit
   absolute growth limits (`growth_limit`). Uncalibrated zero/signed comparisons fail closed.
10. **Cadence consumer integration**: `export_confirmed_reference` exports the confirmed reference
    dictionary for consumption by `assess_complete_cadence` (#2054). All operations fail closed
    on missing, incomplete, or unconfirmed historical evidence.

## Trusted per-task measurement join and durable history (2026-11-05, #2052)

`scripts/ci_regression_measurement.py` is the measurement mechanism #1287's
release evidence and the M6 benchmark pack (#2061) consume. It joins trusted
per-scenario reports (`render_scenario` output) into the per-task measurement
payload `scripts/ci_regression_promotion.py` verifies, and it retains the
authenticated history beyond 30-day Actions artifacts. Everything is
fail-closed and offline-testable; no model, network or GitHub write.

**Identity authentication before publishing.** `join_task_measurements`
authenticates every dimension from caller-pinned, already-authenticated
inputs — run/attempt identity, candidate SHA, per-case fixture hash, backend,
model, environment fingerprint, measurement-source revision and price-table
revision — and requires a complete judge/rubric pin. A stale report SHA, a
case pin disagreeing with the run identity, a reused case hash, a partial
judge pin, a secret-shaped identifier or a malformed attempt counter is
BLOCKED, never projected.

**Task-level measurements with explicit unknowns.** The runner now measures
`queue_seconds` parent-side (`parent_monotonic_ns`, unobserved when no child
spawns), and `observed_usage` surfaces provider-reported
`first_answer_seconds`/`complete_seconds` when present. `vote.Attempt` and
the rendered report carry nullable cache and latency fields; medians exist
only when every planned repeat observed the value. Cache subsets are
accounted separately and are never added into input-token totals — there is
deliberately no `total_tokens` field.

**All physical attempts cost usage.** The per-case ledger keeps every
attempt — planned repeats, retries, failures and repair attempts — with
per-attempt counters, price and source pins, and exact totals (integer sums;
USD settled with `fsum`). Judge/CI usage (`usage_class: judge|ci`) is totaled
separately and never enters product cost or cohort medians; report-sourced
attempts are product executions. The green `run.json` envelope stays strict
(retries and non-active attempts remain unpublished), and the producer's
`--measurement-out` writes the ledger even when the envelope refuses, so a
retry's cost is visible instead of silently dropped. `ci_regression_publish`
stages a validated `measurement.json` next to the records on request.

**Quality-qualified cohorts only.** `qualified_cohort` requires exactly the
three planned first attempts (retry=0, repeats 1-3), every one PASS with
every required measurement present. A correctness-majority PASS with a
missing, failed or truncated measurement does not qualify: the case publishes
no metrics (never zeros) and `eligible_cohorts` omits it, so it can never
establish or improve a #2053 reference. `eligible_cohorts` is the seam the
benchmark pack feeds to `resolve_best_verified_reference`.

**Durable authenticated archive.** `export-archive` seals records,
references, bridges, resets and the lane binding into a portable directory
with a manifest of SHA-256 digests, under the history lock. `restore-archive`
re-verifies every byte against the manifest and re-validates content through
the history readers before trusting it; tampered, partial, symlinked or
conflicting copies are BLOCKED, duplicate import of the same archive is
idempotent, and a destination holding different evidence is never merged
with. Restored evidence is labeled `ARCHIVE_VERIFIED`, never `AUTHENTICATED`:
`ci_regression_evidence --restored-history` seeds its fresh temporary history
from a digest-verified restore so retention-expired cohorts can complete a
baseline view, while the lane binding still refuses to mix trusted lanes.

Negatives covered offline in `tests/ci/test_ci_regression_measurement.py`:
forged/stale identities, reused case hashes, partial judge pins, malformed
counters, cost without a pinned price, mixed price/source rows, tampered
totals, forged qualification flags, duplicate attempt identities, cache
double-counting, overhead leaking into product cost, archive tampering,
partial archives, conflicting destinations and cross-runner round-trips.
This is the mechanism only: comprehensive real cohort campaigns remain M6
(#2061), the consumer stays report-only, and no per-task gate is enabled.
