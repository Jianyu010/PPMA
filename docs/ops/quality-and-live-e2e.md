# Performance, coverage and external acceptance for PR #230

Design entry: [CI gate architecture](agent-ci-gate-design.md). These are implementation
and operation instructions, not evidence that GitHub has deployed the checks.

## Offline PR gate

`make coverage` runs the existing **unit and integration** suite with branch coverage.
It measures all PPMA, contract and CI-script sources, including unimported files; a missing
report/source file or zero branch denominator fails. Budgets are 90% line and 85% branch.
These are aggregate offline coverage numbers, not a claim of pure unit-test coverage or
correctness. Production fake conformance stays separate. Keep boundary/failure/mutation tests;
do not weaken their assertions to raise a percentage. Coverage JSON/XML are uploaded with the SHA.

`make performance` exercises real API -> Runtime -> Core -> SQLite on built-in fake inference.
After 20 warmups, 200 event admissions must meet P95 <=100 ms; admission plus drain <=30 s.
Every event must appear in the committed ledger and no trigger may fail. The report records
sample count, P50/P95, Python/platform and source SHA. This is a generous regression budget for
admission and drain, **not** a production throughput SLO, a load test, or an LLM-latency benchmark.
Establish runner-class baselines before tightening it or adding concurrency/history-size budgets.

Both targets are dependencies of `make check`, explicit CI steps, and protected by the structural
integrity validator. `test` produces coverage as part of the full-suite invocation; `coverage` depends on `test`
and validates that fresh report. Neither `make check` nor CI reruns the full suite for coverage.

Independent [module UT ratchets](module-quality-dashboard.md) expose per-component gaps.
Changed-line coverage and a reviewed exception process remain future work; aggregate coverage
is not a substitute for either.

## Real external acceptance

`make live-e2e` explicitly selects `tests/live` with `@pytest.mark.live`. It is never a dependency
of `check`, `scenarios`, or a PR workflow (invariant 12). It fails on missing configuration,
model/service outage, missing memory/command/outcome, fixture provenance or exhausted budgets.
No `skip`/replay/fixture fallback can substitute for the actual provider.

The smoke take performs:

1. A real HTTPS GET to a read-only third-party JSON service and checks a configured contract key.
2. A disposable PPMA HTTP backend in `record` mode using real configured model calls.
3. A synthetic app reporting a synthetic service-success fact and user request through `/messages`.
4. Memory commit, user-facing command, delivery over SSE, and exactly one app-owned outcome.
5. Verification of real `llm` provenance in the cassette and a sanitized receipt for the exact SHA.

The test uses a declared fixed 0.95 calibration prior for its synthetic app, not model confidence
and not an empirically learned calibration claim. Service response bodies are never sent to models.
It asserts <=240 s elapsed and <=24 recorded model-port responses after the take; backend request
timeouts and the eight-minute workflow timeout are the hard execution bounds. Recorded-port counts
are not a strict upstream request/cost cap (internal retries can add calls); enforce provider-side
quotas too. Token usage is reported, not presented as measured currency cost. Receipts include
a dirty-worktree flag and a digest including nonignored untracked files, so local changes are
not misrepresented as the clean base SHA. Failed runs emit sanitized `passed: false` evidence.
Every drain receives only the remaining shared wall budget, rather than an unrelated per-stage
120 s cutoff. The test first commits the service observation, then asks about it, so timing noise
does not race the two interactive turns. Provider retries, timeouts and failures are never
converted into passes. The public-service smoke is not a statistical model-quality evaluation.

This is a real-service smoke E2E through a synthetic app. It does **not** certify the full health
S1/S2 flow, a real vision provider, real outbound mail/calendar writes, or production connector
idempotency. Those need sandbox accounts and connector-specific assertions/cleanup, and should
be independent protected acceptance jobs. Do not label an HTTP 200 health check alone as that E2E.

## Resolved integration defects

The version-2 scenario evidence gate now reconstructs the entire normalized trace from the raw
ledger and compares it to both the supplied trace and golden, including command arguments,
targets, confidence, outcomes/results, decisions, dispatches and memory. Invalid IDs, nonfinite
JSON and unsupported trace versions fail. Reruns remove stale success receipts, and successful
receipts bind ledger and trace file digests. Seven same-count tampering cases first reproduced
the original bypass, then passed as rejection tests after the fix. A full pinned-suite S1/S2
take also passed this stricter verifier.

Real acceptance exposed a contradiction in the model task framing: it required all commands to
appear in manifest.tools, even though standard UI commands are deliberately absent from that list.
Planning, action and scoring now receive argument schemas derived from STANDARD_TYPES; the
adapter no longer guesses field names or rejects these standard capabilities as undeclared.
Memory intake does not receive the additional schema text. No domain playbook or authorization
was moved into prompts, and the Core's gate/calibration/commit authority is unchanged. Offline
tests assert schema equality with the published contract; the real-provider take then passed.

## GitHub setup and operation

Create environment `live-e2e`, restrict deployment branches to the default branch, require a
maintainer reviewer, and put a scoped, quota-limited `LIVE_LLM_API_KEY` there. Configure:

| Environment variable | Example / meaning |
| --- | --- |
| `LIVE_LLM_BASE_URL` | OpenAI-compatible base URL ending `/v1` when the provider requires it |
| `LIVE_LLM_MODEL` | Exact provider model ID |
| `LIVE_SERVICE_URL` | `https://api.github.com/rate_limit` (public, read-only example) |
| `LIVE_SERVICE_JSON_KEY` | `resources` for that example |

Dispatch **Live external E2E** on the default branch after the reviewed implementation lands.
The workflow rejects other refs, checks out the triggering immutable SHA, installs locked deps,
has only `contents: read`, and exposes the model secret solely to the test step. Only the
sanitized JSON receipt is uploaded; no environment, backend log, cassette, prompt or service body.
Failed/missing receipts fail the upload step. A failed external dependency is unavailable/red,
never evidence of a successful acceptance. No workflow was dispatched or repository secret set
by this local change. The current GitHub billing/spending-limit block needs administrator repair.

Start manually to establish latency, cost and flake evidence. Scheduling and making live acceptance
release-blocking need an owner-approved outage/retry/budget policy. Default PR `merge-gate`, its
Ruleset and maintainer `ready` remain unchanged. Candidate PR code must never receive provider
credentials through `pull_request_target`.
