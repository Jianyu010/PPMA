# Read-only complete-cadence performance decision (#2054)

This is a **non-activating M4 consumer slice**, not a new release gate. The existing
Nightly/Weekly checkpoint, #1557 soak guard, `merge-gate` and release authorization are unchanged.
`scripts/ci_regression_promotion.py::assess_complete_cadence` reports
`EVIDENCE_COMPLETE`, `FAIL` or `BLOCKED` separately from the legacy checkpoint.
Every result has `promotion_authorized: false` and `rollout: REPORT_ONLY`.
Even `EVIDENCE_COMPLETE` means only that an independently authenticated, pinned
synthetic or real input satisfied the **currently supported positive-reference checks**;
it is **not** a full cadence PASS or an instruction to tag a release.

## Input trust boundary

The caller supplies a *trusted owner-approved* nonempty required-case manifest, a
candidate measurement and a confirmed best-verified reference. The callback
`authenticate(payload)` is mandatory for **both** sources. It must independently
verify exact GitHub Actions workflow/run/attempt/SHA, artifact ID and SHA-256,
trusted-main origin, unexpired/append-only provenance, source/price/rubric pins,
and reference revision. It must not trust a self-asserted `authenticated` flag.
There is deliberately **no production authenticator or workflow call site** in
this slice: #2052 and #2053 must supply those proofs first. A callback that
returns true without checking the API is test-only and never valid for production.
An exception from either source's provenance authenticator is classified as
`BLOCKED` / `unverified_provenance`, not `invalid_evidence`, with no exception
text or credentials included in the report.

Each required case pins the exact eight-key set: case_hash (SHA-256), backend,
model, environment, price_revision, measurement_source, rubric_revision and
reference_revision. Missing, empty, non-string or extra keys are rejected even if
the candidate and reference omit the same key. The reference must have a distinct
Actions run ID and artifact ID from the candidate; a self-referential baseline is
BLOCKED, even when its payload claims CONFIRMED. Its candidate must
pass independent hard invariants and have exactly three distinct first-attempt
successful repeats. Every physical attempt, including retries/failures, must have
explicit nonnegative integer model calls and input/output tokens, and USD cost with price/source
identity; each physical attempt's measurement source must match the pinned source, and the declared totals must match the physical attempt sum. The authenticated
producer must independently prove `physical_ledger_complete` (a JSON boolean alone
is insufficient). The separate required `authenticate_ledger(case_id, case, measurement)`
callback must check an independently authenticated #2052 attempt inventory (including
failures, retries and repairs) against this candidate run/attempt/case; merely checking
`physical_ledger_complete` or re-hashing the same candidate payload is not proof.
Missing, false or throwing ledger verification produces `BLOCKED` with the fixed `unverified_physical_ledger` reason and no leaked exception details; a verifier outage must not be misreported as malformed candidate evidence. Required metric values must be finite and cost/token projections
must agree with the physical totals. Usage counters (model calls, input and
output tokens) are reconciled as **exact integers**, including against every
physical attempt; a relative tolerance would hide one omitted retry at large
volumes. Projected and declared counters with a non-integer, negative or non-finite value
are rejected as `invalid_measurement`, not mislabeled as omitted retries.
USD physical attempts are summed using `math.fsum`. Declared totals and metric
projections permit only a bounded absolute addition-roundoff allowance of
`max(1e-12, (physical_attempt_count + 1) * ULP(max(total_values)))`, with
zero relative tolerance and at most 200 attempts. This accommodates producers
that sum float64 addends in a different order, without treating missing paid
attempts as acceptable. Offline tests reject 2e-6 USD omissions even with 100
paid attempts. The tolerance is not a currency-grade precision guarantee;
independent authenticated cost/price evidence remains mandatory.
This is arithmetic reconciliation, **not** independent ledger authentication.
Missing values are never zero.

For a **positive** best-verified reference, the consumer uses the pinned at-most-5%
tolerance and an independent absolute cap/floor. A worse-than-limit observation is
`FAIL`; a greater-than-20% worsening is also listed in `critical_metrics`.
A greater-than-20% drop in comparable input/output tokens is listed in
`completeness_warnings` and yields `BLOCKED` (`token_completeness_review`) even if
other metrics pass; exact 20% is not flagged. A token metric present on only one
side is `BLOCKED` as missing comparison. This is a conservative truncation signal,
not a claim that all shorter responses are incorrect. Already detected
`completeness_warnings` and `critical_metrics` remain visible even if a later
required case fails provenance, ledger, metric or pin validation; the final
verdict remains `BLOCKED`. Missing
case/metric, stale candidate, wrong pins, unknown costs, incomplete retry ledger,
NO_BASELINE, unconfirmed history (fewer than six cohorts), hard failure and forged
provenance are `BLOCKED`. Zero/signed references and noise-adjusted limits are
intentionally `BLOCKED` until #2053 supplies their approved calibration contract.
A rolling-five advisory report is **never** an accepted best-verified reference.

The candidate and confirmed reference may contain **additional optional measured cases**;
only the trusted manifest's required case IDs are assessed. Every required case must
exist in both sources. Optional case rows cannot satisfy missing required rows or
contribute to required-case PASS. The 5% tolerance and 20% critical thresholds
use a narrow floating-point boundary allowance (relative/absolute 1e-12) so
mathematically equal boundaries are not classified differently due to binary
rounding; clearly out-of-bound values still fail. Offline tests cover both
lower-is-better cost and higher-is-better accuracy directions.

## Validation and activation still missing

`python -m pytest tests/ci/test_ci_regression_promotion.py -q` exercises synthetic,
zero-network positive and negative decisions. The code has no side effects or
release permissions. Before connecting it to Nightly/Weekly, implement and test:

1. #2052 authenticated physical-attempt measurement, pinned provider price/source,
   long-term append-only archive and independent cross-runner restore.
2. #2053 confirmed non-drifting best-verified references, calibrated zero/signed/noisy
   bounds and bridge/reset audit; ensure all required metrics are enumerated by an
   approved manifest, not an untrusted report.
3. #2061 genuine fixed workloads, complete three-repeat `run.json` and approved
   300-call/45-minute daily and 1,500-call weekly budgets.
4. #1284/#1288 exact-SHA physical E2E and human approval, then a separate policy
   activation change with positive and negative end-to-end promotion tests.

Until then the legacy workflow may remain green for its **narrower** contract, but
complete cadence performance assurance is BLOCKED and #1287 stays Open.
