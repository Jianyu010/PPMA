# CI enforcement and cross-repository compatibility

Follow-up to [PR #230](https://github.com/ThinkFlowLab/PPMA/pull/230) and
[its compatibility review](https://github.com/ThinkFlowLab/PPMA/pull/230#issuecomment-6165778476).
ADR-0012 and ADR-0021 retain separate contract and scenario backend pins.

## Which repository checks what?

| Change | Blocking evidence | What does not block the PR |
|---|---|---|
| PPMA PR | `make check`: published contract compatibility against the latest `contracts-v*`; tier 3 fixture S1+S2 against `ci/suite.ref` | Whether suite main has adopted the newest PPMA commit |
| Suite PR | Its declared published `ppma-contracts` and pinned backend `ci/ppma.ref`; independent-app checks in the suite | A newer PPMA release merely existing |
| Main/main drift | Tier 5 nightly reports failures and opens the nightly issue | Drift does not change another PR's `merge-gate` |
| Pin advance | Deliberate PR with lockfile, scenarios and reviewed golden diff when behaviour changes | No automatic follow-latest update |

PPMA protects shipped consumers. A suite proves it works with its declared dependencies.
These are complementary checks, not a requirement to synchronize both repositories' HEADs.
The release/tag pin is the north-contract dependency; `ci/ppma.ref` is the scenario backend.
They serve different purposes and need not have the same SHA.

No newest-core or newest-contract equality gate is added. The nightly main/main job may fail;
it is advisory with respect to PR admission and is not a required PR check. The existing
workflows and byte-identical `ci_*.py` copies are retained.

## Contract evolution and future runtime admission

ADR-0024 (#247) makes enum additions extensible with a documented tolerant-reader fallback.
The `app` origin retains its meaning on the wire. Do not revive #230's `app` to `inferred`
projection or test every enum addition as breaking. Required-field removal and incompatible
type changes still need the release/migration process.

Bridge runtime negotiation is **planned** under #137. A future host advertises explicitly
supported contract versions and capabilities. It can accept a connector requiring 0.2.0 while
running 0.3.0 if 0.2.0 is supported and required capabilities exist. A different version string
alone cannot justify rejection. Reject unsupported versions or missing required capabilities.
An unknown contract is not automatically supported just because it is older.

A supported-window policy (for example current and previous minor) needs a separate reviewed
decision and consumer tests before enforcement. Age within that window should warn, not force
an upgrade. No window or runtime handshake is implemented by this tooling change.
Do not wire #230's `PIN_REQUIRED` bridge-sync placeholder into a blocking job: VERSION/SHA
equality cannot prove protocol semantics or real connector behaviour.

## Reproducible security checks (#268, consolidated into #230)

`uv sync --locked` installs `bandit[toml]==1.8.6` and its dependencies from `uv.lock`.
`make security` runs `scripts/security_gate.py` in that interpreter. `make check` and the
existing `check` job both run it. There is no additional required status to configure.

- Sources: `src`, `contracts/src`, `conformance/src`. Tests are not production scan targets.
- Medium/high severity findings at every confidence level block. Low severity findings are
  outside this threshold; the scan is not a claim that every security issue is excluded.
- Missing source packages, syntax/scan errors, unavailable tools and invalid reports also fail.
  Bandit can return zero despite skipping a syntax-error file, so its JSON `errors` is checked.
- No baseline file or globally disabled rule. The HTTP transport has one local B310 suppression
  after explicitly allowing only HTTP(S). SQLite uses literal parameterized SQL.
- `uv run --locked pytest tests/ci/test_security_gate.py` executes the real scanner on unsafe
  input in each production distribution, safe code and malformed Python.

## Structured CI integrity (#270, consolidated into #230)

`make ci-integrity` parses YAML with a locked PyYAML dependency (including Actions' `on`
key), rejecting duplicate keys and aliases. It checks actual jobs, events, commands, skip
conditions, failure propagation, locked Makefile recipes and the one Ruleset template at
`.github/rulesets/ppma-main.json`. The duplicate `ci/main-ruleset.json` is removed.
Negative tests cover removing/commenting a step, `if: false`, `continue-on-error`, shell/env
overrides, `|| true`, deleting a Make prerequisite and redirecting policy execution to PR code.

`check` runs this offline validator. Once merged into the default branch, `integrity.yml`
also runs trusted default-branch policy against the PR checkout as data, with read-only
contents permission and no persisted checkout credentials. It never imports, installs or
executes code from the candidate. `ci-integrity` joins `check` and `hygiene` in the reviewed
merge gate; a failed integrity run revokes a previously green `merge-gate`.
The shared `ci_*.py` scripts stay byte-identical to the suite; this extra control-plane
workflow is currently PPMA-specific.

GitHub resolves `pull_request_target` workflow definitions from the default branch.
This trusted control-plane workflow cannot be activated merely by editing a personal branch.
See [GitHub's trust model](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target).
Until that workflow lands, personal-branch CI tests the local validator and its mutations;
it does not prove a malicious PR cannot delete its own validator.

The single template requires `check`, `hygiene`, `ci-integrity`, `merge-gate`, an up-to-date
branch, a code-owner approval and resolved review threads. No bypass actors are configured.
It is a deployment artifact, not an assertion that the server has enabled those protections.

## Personal-branch acceptance and remaining P0 evidence

This change does not deploy repository policy. Templates, local tests and an effective GitHub
ruleset are separate evidence. On 2026-10-15 the accessible ruleset listing returned only
`no force push`. Actions are enabled: #269's check and hygiene completed successfully.
The local CLI credential has push permission, but no admin/maintain permission. Track
effective policy deployment and real merge-denial acceptance in #163.

1. File-level P0-3/4 are implemented above. The one-off personal-branch push trigger was
   removed after acceptance. Prior green / deliberately red / restored-green run links in #230
   remain historical evidence, not a claim that the latest hosted run succeeded.
2. An administrator applies/audits the main ruleset after trusted workflows are available
   on the default branch. Do not deploy a required check before it can report on PRs.
3. Record a failing PR's HEAD, check runs, effective ruleset and denied merge; repair it and
   repeat at the new HEAD. Agents never add `ready`. A red test alone does not prove merge denial.
4. Keep bridge host, connector conformance, supported-window admission and crash/retry effect
   invariants under #137 until the actual implementation can be exercised.

## PR consolidation

At the user's request, #269's security changes are incorporated into #230 along with #270.
The merge preserves both histories and the current main tree, including ADR-0024/#247 and
demo drain/recovery fixes. Obsolete `app` projection, a new top-level `ppma.contracts` package,
runtime admission prototypes and `PIN_REQUIRED` bridge gates are not part of the final change.
Their earlier commits remain recoverable in #230's history; the actual bridge work is #137.
No public schema, scenario pins or golden traces are changed by this consolidation.


## Review ownership decision (#277) and remaining blind spots

The deployable Ruleset template currently requires code-owner GitHub approval in
addition to ADR-0021's maintainer `ready` label. That is not yet an adopted policy:
#277 requests an explicit owner decision and a backup/absence procedure. Do not deploy
this template without resolving the governance conflict and aligning the ADR.

The integrity validator is a structural guard, not a full proof that every Python
script or Makefile target remains semantically effective. It now rejects removal of
required targets, no-op replacements of primary commands and `override RUN` changes,
while permitting additive `make check` targets and reviewed checkout Action upgrades.
A malicious rewrite inside an otherwise intact Python gate, indirect Makefile
substitutions or a changed dependency implementation can still escape static policy.
CODEOWNERS review, full `make check`, scenario tests and the maintainer decision are
distinct controls, not interchangeable with the YAML validator.

The integrity workflow runs from main and uses read-only candidate access. Its
separate fail-only revocation job uses `github.event.pull_request.head.sha`; a
`pull_request_target` workflow_run's `head_sha` can instead point at the base.
The workflow_run revoker uses a candidate SHA only when GitHub supplied a PR
association. Ruleset activation, run rerun behaviour and real denied-merge acceptance
remain to be demonstrated by an administrator (#163). The personal-branch trigger
has been removed after prior red/green acceptance.

Opt-in LLM review is incorporated into PR #230 as advisory-only (issue #275)
(ADR-0025), without changing required contexts or autonomous `ready` approval.
CI Integrity also checks the advisory AI workflow's trusted base checkout, opt-in,
least-privilege permissions, secret scope, allowed executable steps and cancel policy;
negative mutation tests demonstrate failure when these safeguards are removed.
This is a workflow-structure guarantee, not a proof of model quality or data privacy.

For the staged Agent-CICD G0-G6 mapping (local checks, PR, Ready, main, nightly,
release and canary), quality oracles, dashboards and rollout plan, see
[PPMA Agent CI/CD Gate Design](agent-ci-gate-design.md).
Future Actionlint / ShellCheck / documentation tools are proposals, not yet
required checks and not claimed to be installed or passing.
