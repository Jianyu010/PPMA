# Local LLM design handoff: validation record

Date: 2026-10-23 (Asia/Shanghai). Part of #773.

This revision documents optional local deployment, a HyperAgent-owned local/API router,
paired shadow learning, asymmetric fallback and one shared 30-second interactive reply deadline.
It does not implement these features or install a runtime/model. The **124 acceptance cases**
are planned cases, not newly implemented or executed product tests.

The user explicitly replaced strict endpoints with **0=local-first and 100=API-first**;
both permit the other engine as fallback. Local backs up API availability, while API backs up
local technical/quality failures, within independent permissions and at most one target switch.
API-only remains a complete path. Hardware inspection recommends at most three catalogued
choices; installation starts only after the owner selects a model and requests installation.
Technical installation success and per-task quality eligibility are separate states.

Routing remains behind the existing Agent port in HyperAgent. Core owns task framing,
labels, semantic criteria and commit. A proposed read-only shared AnswerReview contract
requires Core-side review and conformance in the same implementation increment; it is not
an already available main API. There is no Core router, TargetedAsks port or local-specific
converse candidate shape. The current converse TextShape has no universal factual verifier.
API/local agreement is weak reference evidence, checked against independent anchors and
Core-confirmed corrections; it is not a per-answer truth probability.

The historical records below preserve earlier gates and designs. The earlier strict-endpoint,
fixed-threshold and 82-case design is superseded by this revision and must not be implemented.

## Source and scope

- Original inspected `origin/main`: `5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f`.
- At the initial fetch, `origin/independent_feature/local_llm` pointed to the same commit.
- GitHub's main-ref API independently returned that SHA.
- Issue #773, related issue states, and #165's implementation-limitation comments were read.
- Work is isolated from the dirty Missions checkout in a separate worktree. Product source,
  ADRs, dependencies, CI workflows, issue assignments, and main were not changed by this design.

## Document validation

- All 25 numbered sections and 124 unique planned acceptance IDs are checked.
- Twenty repository source paths remain pinned to the inspected product baseline
  `0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd`; existing regression paths are checked.
- Desktop and branch documents match; inline and standalone Mermaid sources match.
- The current English Mermaid renders with 18 nodes and 16 edge labels, with no detected
  node/label overlaps; the rendered result was visually inspected.
- Synthetic numerical checks cover the 43/50 reference example, cost/risk/latency selection,
  frozen-input preference monotonicity, tie behavior and shared-deadline allocation.
- These checks validate document structure and arithmetic, not router or installer behavior.
  Results are stored in `document-validation.json` and `dual-fallback-policy-review.json`.

## Existing-code checks actually executed

`uv sync --locked` succeeded. `make check` was run against the source above plus documentation:

| Check | Result |
|---|---|
| suppression gate / Ruff / format | passed; 1,088 Python files formatted |
| strict mypy | passed; 889 source files |
| import architecture | 16 contracts kept, 0 broken |
| pytest | **5,891 passed, 11 skipped, 7 deselected**, 7 warnings; 281.21 seconds |
| review-tool unit tests | 85 tests passed |
| conformance fake/dev | 49 passed, 11 skipped |
| conformance fake/strict | 8 passed, 52 skipped |
| conformance default/dev | 49 passed, 11 skipped |
| conformance default/strict | 8 passed, 52 skipped |
| linking / calendar conformance | 2 passed / 2 passed |
| generated contracts | current; 67 files |
| contracts-breaking, first invocation | could not run: oasdiff missing from the host PATH |

The initial `make check` command therefore exited 2, not 0. A task-local oasdiff v1.33.0
Darwin release was then downloaded and verified against the release asset's SHA-256:
`2a479337c15afdcbf0b1e89c0b4d0cf0176472dbc11483358fed1f831d1e46c5`.
With only that tool directory added to the command's PATH, `make contracts-breaking` passed:
**no breaking changes vs contracts-v0.6.0**. No unrelated source or test was changed to obtain
that result. The initial run and failed target are retained as evidence rather than rewritten
as a green first run.

## Final full run after synchronizing main

During delivery, main advanced to `a6f7211b68dc4958e47d68e3630aae6e073f66c2` (#1075,
CI evidence/redaction and soak changes). It was merged into the feature without conflicts,
preserving both main history and the design commit. The model/ask/engine and cited ADR paths
are unchanged between the original analysis baseline and this main update.

With verified oasdiff supplied in a task-local PATH, a **new full `make check` passed, exit 0**:

- Started: 2026-10-23 18:21:18 +08:00; completed: 18:27:09 +08:00.
- Source merge commit: `f7aa76b6e9135c469af124bc3eee8645a7e1c196` (contains the main update).
- Pytest: **5,929 passed, 11 skipped, 7 deselected**, 7 warnings, 273.95 seconds.
- Lint, formatting, strict types, all 16 import contracts, review-tool tests, all four
  conformance profiles, linking/calendar conformance, generated contracts and breaking-change
  checks passed. No breaking north-contract changes vs `contracts-v0.6.0`.
- Subsequent handoff/validation edits are Markdown only; no tested product Python, dependency,
  contract or workflow file was edited by this feature.

Tests used the repository's normal non-live selection. No real local LLM, GPU, cloud inference,
or quality evaluation was run for this feature. These results establish the existing-code
baseline; they do not certify a proposed router implementation or its accuracy/cost benefit.

## Earlier revision check before the final main advancement

Main advanced to `a1d4a9ba207d1aabd28eb201586c01bd0e6a830d` (#1306). It was merged normally
into the feature as `6f910c89ebb39e44cfba6b1c61ce9bd6745bf9f4`. The added main history includes
dashboard, CI, versioning, settings and ingestion fixes; the ask/engine contracts and the
ADR-0028/0033 boundary remain unchanged. Source citations now use this inspected main.
Main also supports tier-1-only PRs targeting non-main branches (#1298/#1300); this does not
make direct feature pushes run CI, and no PR was created here.

A new `uv sync --locked` and complete `make check` both passed, exit 0:

- Started 2026-10-23 20:31:02 +08:00; completed 20:36:55 +08:00.
- Source head: `6f910c89ebb39e44cfba6b1c61ce9bd6745bf9f4`.
- Pytest: **6,085 passed, 11 skipped, 7 deselected**, 7 warnings, 270.85 seconds.
- Strict mypy: 903 source files. Review-tool tests: 85 passed. Dashboard tests: 174 passed.
- Lint/format, import architecture, all four conformance profiles, linking/calendar,
  generated contracts and breaking-change checks passed. No breaking changes vs
  `contracts-v0.6.0`. Verified oasdiff remained task-local in the command's PATH.
- The subsequent feature diff is documentation/Mermaid only. New router/slider acceptance
  cases, actual local inference, real API inference and quality evaluations were not run.

Local logs: `make-check-hyperagent-revision.log` and
`make-check-hyperagent-revision-result.json` in the evidence directory below. Older check
records above are retained as historical evidence, not substituted for this latest run.

## Final delivery check after the JiuwenSwarm main update

During the final ref check, main advanced again to `0a7a5b5ef582e70225cae6a90a0b0f2a5fd31bfd` (#1297).
It adds the JiuwenSwarm A2A backend, including engine settings, UI, credentials and roster
changes. It was merged normally as `3dc91386e642789f12bca494c6f85290bed34920`. The handoff now
pins its source links to that main, preserves A2A attestation/remembered settings when the
feature is off, and requires the slider's API target to remain an OpenAI-compatible LLM API;
a delegated A2A agent is not silently treated as that target. Shared KEYED_KINDS iteration and
mission delegation are covered in the compatibility plan.

A new `uv sync --locked` and complete `make check` both passed, exit 0:

- Started: 2026-10-23 20:53:47 +0800; completed: 2026-10-23 20:59:46 +0800.
- Pytest: **6,123 passed, 11 skipped, 7 deselected**, 7 warnings, 276.11 seconds.
- Ruff/format: 1,120 files; strict mypy: 906 source files; import contracts: 16 kept, 0 broken.
- Review-tool unit tests: 85 passed; dashboard unit tests: 174 passed.
- All four conformance profiles, linking/calendar, generated contracts and contracts-breaking
  passed. No breaking north-contract changes vs `contracts-v0.6.0`.
- Logs: `make-check-slider-delivery.log` and `make-check-slider-delivery-result.json`.

The feature adds documentation/Mermaid only relative to this main. These checks do not
implement or certify the 72 proposed router/slider cases, local model quality, a live A2A
service, or real API calls. No product-source edit was made to obtain a green result.

After that full gate, main advanced to `1a5a12c6801122f257b323243ca736cbc086a2eb` (#1327).
This changes only the JiuwenSwarm plan and status Markdown. It was merged into the feature;
product code, dependencies, contracts, workflows and test inputs are identical to the tested
source above. Document validation and diff checks were repeated; the passing full gate was
reused for this unchanged product tree rather than claimed as a new run. Source citations
remain pinned to the inspected code baseline `0a7a5b5e`.

## Historical quality-routing design review, before the new preference/fallback requirements

This historical review used strict endpoints and a fixed evidence threshold. Those policy
choices are superseded by the current handoff; its earlier arithmetic record is retained
only as historical evidence.

The issue was re-read and main/feature refs were refreshed: main remains
`1a5a12c6801122f257b323243ca736cbc086a2eb`, with the already tested product source unchanged.
ADR-0028, the ask port, answer parsing and the Core converse path were inspected. Findings and
corrections are:

- The old task-floor/input-pressure score did not define a reproducible derivation. The
  document now specifies exact model/contract/configuration identities, technical buckets,
  missing/stale-profile behavior, and a conservative evidence threshold for the slider.
- Offline evaluation, online technical validity, and semantic validity are different signals.
  A technically valid response records semantic quality as not assessed by HyperAgent.
  Converse does not currently supply a general semantic verifier on its way to reply/commit.
- Both local and API outputs undergo the same generic technical validation; an API response
  is not a truth label or an unconditional successful branch in the diagram.
- Per-bucket corpus/rubric requirements, failure accounting, challenge cases, version
  invalidation and cold-start behavior are now explicit. Numerical gates are proposed v1
  engineering defaults, not accepted-ADR requirements or measured PPMA model performance.
- D0–D5 do not complete all of #773. D6 requires task-level semantic validation and a reviewed
  further-reasoning contract before it can claim quality-triggered escalation. No new shared
  model-target or quality field is pre-authorized by the document.

The Wilson lower-bound example was checked against an independent numerical inversion of
the binomial score statistic. The 198/200 example yields 0.9642782383 (964278 ppm); at slider
25 the threshold is 962500, while at 75 it is 987500. These are synthetic arithmetic examples,
not local model measurements. Monotonicity was checked for 301 score points across all 99
intermediate positions, including each integer threshold and adjacent points. Results are in
`routing-policy-arithmetic-review.json`.

Document validation, desktop/repository equality, source-link checks, Mermaid rendering and
visual inspection, and `git diff --check` passed. Ten additional planned acceptance cases
cover bucket matching, score calculation/boundaries, profile invalidation, evaluation leakage,
technical-versus-semantic validity, API validation and honest completion scope. No production
tests, model weights, runtime API calls or model-quality evaluations were added or run.

The product/dependency/contract/workflow/test tree still matches the full passing gate at
`3dc91386e642789f12bca494c6f85290bed34920`; the diff outside `docs/` is empty. The earlier
6,123-pass full gate is reused for this unchanged product tree, not represented as a new run.
Only the documentation and Mermaid design are revised in this review.

## Current optional-deployment and dual-fallback review, 2026-10-23

The user confirmed preference endpoints and a total 30-second interactive deadline, then
requested optional hardware-based model selection and installation. The handoff now specifies:

- API-only, managed installation, and attaching an existing local service; no implicit
  downloads when viewing settings or when the API fails.
- Separate installation, service and task-quality states; audited catalog identities;
  runtime/hash/platform validation; cancellable, resumable and idempotent jobs; ownership-aware
  reuse/removal; and no automatic takeover of an external Ollama instance.
- Read-only detection on this Mac: Apple M2 Pro, arm64, 16 GiB unified memory. The proposed
  Qwen3.5 4B starting candidate and 2B/9B alternatives were checked against current official
  Ollama pages. They are candidates for validation, not PPMA performance/quality certifications.
- An API-first request can sample the same input to local without waiting for its result.
  Core-owned comparison rubrics, unknown accounting, independent anchors, held-out windows,
  version invalidation and sampling-bias reporting precede profile publication. Comparison
  and audit API costs count toward net savings; agreeing with an API is not truth.
- API availability failure may use local; local technical or Core-defined quality failure may
  use API. A frozen request has at most one target switch, never returns a previously rejected
  candidate, and can promote an existing matching shadow without duplicating work or usage.
- Queueing, preparation, calls, checks and reply processing share the same 30-second deadline.
  A cancelled future does not prove GPU work stopped; non-preemptible work remains busy.
  In-flight atomic Core commits retain existing idempotent recovery semantics.
- The new shared review/control-plane contracts remain proposals under ADR-0028 review and
  conformance rules. No Accepted ADR, product source, dependency or workflow is changed.

The synthetic cost example chooses local at s=25 (J_local=0.3166667 vs J_api=1.0333333)
and API at s=90 (J_local=1.1833333). The conservative reference example is 43/50=0.86,
with a two-sided 95% Wilson lower bound of 0.7381354280. These are arithmetic examples,
not measured model results. The old fixed-threshold arithmetic is no longer the active policy.

The unchanged product tree reuses the full passing gate at
`3dc91386e642789f12bca494c6f85290bed34920`: 6,123 passed, 11 skipped, 7 deselected. No new
full product test run is claimed. Current document/diagram checks and the diff outside `docs/`
are checked again before delivery. No runtime or weights were installed, and no model-quality,
latency or cost-saving result was measured. Final branch refs are recorded after push.

## Branch delivery contract

Only `independent_feature/local_llm` receives this documentation. The final remote-ref and
main-ancestry check is recorded in the local delivery manifest after push. No main PR,
auto-merge, model installation, or unattended branch-sync schedule is created here.
Subsequent development must refetch main and follow the handoff's merge/check/push procedure.

Local evidence directory: `/Users/edge/Desktop/PPMA/artifacts/local-llm-handoff-2026-10-23/`.
It contains the issue snapshots, source baseline, full check logs, diagram and document
validation, and the final delivery manifest.
