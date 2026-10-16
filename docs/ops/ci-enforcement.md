# CI enforcement and cross-repository compatibility

Design entry: [CI gate architecture](agent-ci-gate-design.md). This document defines
execution, trust and rollout; measurement details live in the linked operational guides.

## Checks and dependency ownership

| Change | Blocking evidence | Observation only |
|---|---|---|
| PPMA PR | `make check`, hygiene and trusted integrity; maintainer `ready` then fixture S1/S2 against `ci/suite.ref` | Suite main adopting the newest PPMA commit |
| Suite PR | Its published `ppma-contracts` dependency, `ci/ppma.ref` backend and independent-app checks | A newer PPMA release existing |
| Main/main drift | Nightly diagnostic and failure Issue | Does not alter another PR's admission |
| Pin advance | Deliberate dependency PR, scenario results and reviewed golden changes | No automatic follow-latest gate |

Contract tags are consumer API dependencies; scenario SHAs select a backend. They need not
match. ADR-0024 makes enum additions extensible and preserves `StatementOrigin.app`.
Required-field removal and incompatible type changes still require versioning/migration.
Bridge capability/version negotiation and a supported-version window remain #137 work;
VERSION/SHA equality is not protocol conformance.

## Reproduce deterministic gates

`uv sync --locked` installs the locked toolchain. `make check` runs the same gates as CI:
lint, strict types, import boundaries, integrity, security, fresh test coverage, isolated
module UT, offline performance, fake HTTP conformance and contract drift/compatibility.
The full suite runs once through `make coverage`; `make test` remains directly usable.
See [quality budgets and external acceptance](quality-and-live-e2e.md) and
[module UT / Issue metrics](module-quality-dashboard.md).

`make security` uses locked Bandit 1.8.6 over all three production distributions.
Medium/high findings at every confidence, missing inputs, syntax/scanner errors and invalid
reports fail. There is no baseline or globally disabled rule. HTTP(S) transport has one local
B310 suppression; SQLite uses literal parameterized SQL. Unsafe/safe/malformed scanner
fixtures prove actual rejection, rather than only testing a command string.

## Trusted control plane

`make ci-integrity` parses bounded YAML, rejecting aliases and duplicate keys. It validates
events, permissions, immutable checkout identities, guarded commands, failure propagation,
locked Makefile recipes and `.github/rulesets/ppma-main.json`. Mutation tests cover deletion,
commenting, `if: false`, soft failures, shell/env overrides, stale coverage dependencies,
candidate policy execution and no-op recipes. Additive check targets and reviewed Action
major/SHA upgrades remain possible.

After merge, `integrity.yml` uses default-branch policy on `pull_request_target`; it reads
the separate candidate checkout as data, never imports/installs/executes candidate code.
Contents access is read-only and checkout credentials are not persisted. A failed run's
separate status-writer revokes `merge-gate` on the PR head. The workflow-run revoker resolves
target-workflow PR associations instead of trusting the base `head_sha`.
Shared `ci_*.py` control scripts remain byte-identical to the suite.

AI review is advisory and opt-in (ADR-0025, #275). Integrity also protects its trusted base,
minimal permissions, secret scope, allowed steps/jobs and stale-run cancellation. Operational
limits and disclosure: [AI review](ai-review.md). Structural validation is not a proof of
model quality, data privacy or the semantics of arbitrary Python/dependency changes.

## Scenario evidence and external acceptance

PR G2 runs the candidate with the pinned suite; nightly pairs main with suite pinned/main.
`ci_scenario_evidence.py` independently reconstructs the complete version-2 trace from raw
ledger, checks it against trace/golden, and binds paired SHAs and file digests in the receipt.
Missing take directories, logs, malformed/nonfinite data, changed command semantics, missing
or duplicate outcomes and mismatched golden fail. Artifact upload fails if evidence is absent.
Fixture inference exercises real App services; it does not make external model calls.

Protected `live-e2e.yml` is manual/default-branch only. Its real-service/model smoke, required
environment configuration, hard timeouts and sanitized evidence are specified in
[external acceptance](quality-and-live-e2e.md). No candidate PR receives provider secrets.

## Deployment acceptance still required

The Ruleset template requires `check`, `hygiene`, `ci-integrity`, `merge-gate`, an up-to-date
branch and resolved threads, with no bypass actors. Per the
[owner decision in #277](https://github.com/Jianyu010/PPMA/issues/277#issuecomment-6189277514),
maintainer `ready` is the human-review signal. The template and validator require zero GitHub
approvals, no CODEOWNER approval and no last-push approval. CODEOWNERS only routes reviewers.
ADR-0021 records this clarification in its Decision; mandatory owner approvals remain deferred
until ownership and absence/backup arrangements are established. This PR does not deploy policy.

An administrator must first restore GitHub billing/spending capacity, confirm the trusted
workflows are available on main, then audit/apply effective policy. Record a failing current
PR HEAD, all check runs, the effective Ruleset and an actually denied merge; repair and repeat
at the new HEAD (#163). Red/green tests alone do not prove enforced merge denial. Agents never
change `ready`. Full live health/vision and connector write/recovery acceptance remain separate.
