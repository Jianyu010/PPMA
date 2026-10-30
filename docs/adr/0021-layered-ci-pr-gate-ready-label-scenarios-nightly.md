# ADR-0021: Layered CI — PR gate, `ready` label, scenario gate, nightly

- Status: Accepted (2026-10-16, owner), as amended below (#117, #318, #330, #440–#443, #527, #545)
- Date: 2026-10-13
- Amends: ADR-0010 ("CI runs `make check` and nothing else")
- Amended 2026-10-16 (#318, owner): tier 3 (the scenario gate) and the nightly's takes are
  removed with the fixture backend (#278). See "Amendment" at the end.
- Amended 2026-10-16 (#330, owner): tier 5 becomes a live-model soak judged on errors, liveness
  and metrics, and CI moves to a dedicated machine that GitHub only triggers. See "Amendment 2"
  at the end.
- Amended 2026-10-17 (#440–#443, owner): an automatic route to a green `merge-gate` (tier 1 +
  clean AI review), automatic merges, the soak nightly on hp-laptop, and automatic contracts
  releases. See "Amendment 3" at the end.
- Amended 2026-10-18 (#527, owner): a stable version next to the rolling `main`: `ppma-v*` tags
  every other Friday, proved by the nightly, the live tests and an upgrade test, released by
  merging a bot-opened release PR. See "Amendment 4" at the end.
- Amended 2026-10-18 (#545, owner): no gate needs a person's `ready`. CI-sensitive paths, ADRs,
  AGENTS.md §4 and the stable release PR take the automatic route like any PR. See "Amendment 6"
  at the end.
- Proposed 2026-10-23 (#1262): every `main` commit has a build version, a dev build
  `X.(Y+1).0.devN` of the next release derived from history, and no PR carries one; Amendment 4's
  backport patch is retired for 0.x. See "Amendment 13" at the end.
- Proposed 2026-10-23 (#1303): the patch number belongs to the nightly. A green full nightly tags
  `ppma-vX.Y.(Z+1)`, merges are `X.Y.(Z+1).devN`, and stable is `X.Y.0` only; supersedes
  Amendment 13's format. See "Amendment 14" at the end.
- Proposed 2026-10-24 (#1337): `devN` counts merges into `main` (first parents), not every
  commit; supersedes Amendment 13's count and its "Rejected: exactly +1 per merge". See
  "Amendment 15" at the end.
- Proposed 2026-10-27 (#1553, #1293): the GUI browser lane runs on the CN tier-1 pool, because no
  `ppma-gate` host can install the pinned Chromium; supersedes Amendment 12's "no other job joins
  a CN pool" for that one workflow. See "Amendment 17" at the end.

## Context

ADR-0010 made CI one layer: `make check` on every PR event and on pushes to `main`. It catches
lint, types, import boundaries, unit tests, conformance against `--profile fake` and contract
drift. It never runs PPMA the way the demo does, so a PR can pass and still change what PPMA does
in a full take: a command dropped, a brief repeated, an outcome lost. Nothing re-checks `main`
after merges in either repo, and nothing records that a human accepted a change before it merged.
Several agents and people now open PRs in parallel, and agents act through the owner's GitHub
account, so "who opened it" says nothing about whether anyone looked.

A full S1+S2 take on `--profile demo` (hand-written fixture inference, no model calls) runs in
about 30 s unsettled (about 90 s settled, see below), plus about a minute to install, so a
behaviour check per PR is affordable. Measured on 2026-10-12/13: unsettled `--auto` takes are not
reproducible. Apps report events and outcomes asynchronously and the director moved the clock
before they landed; over five takes S2's monitoring escalation came at three different times and
the S2 ending was sometimes missing. With the director waiting after every clock move and beat
until PPMA's ledger is still (`--settle`), three takes issued the same 24 commands, matching the
S2 story; their full ledgers still differ in the order of two app reports inside one beat.

Alternatives considered: keep one layer and add the takes to `make check` (slows every push,
including drafts, and makes every contributor install the suite); run takes only nightly (finds a
broken behaviour after it merged); compare full ledgers byte for byte (fails on the known race,
so it would be ignored).

## Decision

1. **Five tiers, each a `make` target that runs locally** (ADR-0010's rule kept: a CI-only
   failure is a bug in CI):

   | Tier | Trigger | Runs | Make target |
   |---|---|---|---|
   | 1 · PR gate | PR ready for review, every push to it (drafts skipped); push to `main` | `make check` (`check`); PR rules + secrets scan (`hygiene`) | `check`, `hygiene`, `secrets` |
   | 2 · Review | tier 1 green | a maintainer reads the PR and adds the `ready` label | — |
   | 3 · Scenario gate | `ready` added | full S1+S2 takes on `--profile demo`, invariants, trace vs golden | `scenarios` |
   | 4 · Merge | `merge-gate` green | a human merges | — |
   | 5 · Nightly / weekly | schedule on `main` | tier 1 + takes against the pinned and the `main` partner; 2 takes nightly, 5 weekly | `nightly` |

   The same tiers, labels, check names and scripts run in both repos. `scripts/ci_gate.py`,
   `scripts/ci_hygiene.py` and `scripts/ci_nightly.py` are byte-identical (PPMA's are canonical
   and tested; the suite's plan-sync check compares them).

2. **`ready` means "a maintainer reviewed this commit".** Only repository role `admin` or
   `maintain` may add it (today: the two admins). It stands only on a commit whose tier-1 checks
   (`check`, `hygiene`) passed, on a non-draft PR that GitHub has computed to be free of conflicts;
   otherwise it is removed with a comment. New commits remove it, so the approval always matches
   the code that ran tier 3; so does an edit of the title, body or base, which hygiene re-checks
   and the squash commit takes its message from.
   **Agents never add or remove `ready`** (AGENTS.md §12); a client-side Claude Code
   PreToolUse hook can block it for Claude sessions that install it.
   Agents act through the owner's GitHub account, so GitHub itself cannot tell them apart; a
   separate bot identity for agents is a follow-up.

3. **The gate runs from `main`.** `gate.yml` runs on `pull_request_target`, so the workflow and
   `ci_gate.py` that judge a PR come from `main`, not from the PR. The PR's code runs only in the
   scenario job, only after an accepted `ready`, with a read-only token and the read-only deploy
   key of the partner repo. Changes to CI-sensitive files (workflows, Makefile, CI scripts, `ci/`,
   lockfiles) are flagged by `hygiene` for the reviewer.

4. **`merge-gate` is the one status to look at.** A commit status posted by the gate: pending while
   waiting for `ready` or while the takes run; success only when `ready` is on, tier 3 passed,
   tier 1 still passes, and the commit is still the PR's head; failure otherwise. A tier-1 run that
   fails later (a re-run after `ready`) fails it again (`workflow_run`). Because a status belongs to one commit, a
   new push never inherits a green gate. For the same reason a newly opened PR resets the status
   of its head to pending, and the gate never passes a head that another open PR shares. A green
   gate on a head that is behind `main` is stale (the takes did not include the newer `main`), so
   the ruleset also requires branches to be up to date; updating the branch is a new commit,
   which drops `ready`. Until the ruleset exists, merge only a PR that is up to date with `main`. From 2026-10-16 (after the demo) a ruleset on `main`
   requires a PR and `merge-gate`, if the organisation's plan allows it; until then it is a
   convention.

5. **Takes are settled; what a take must reproduce is the trace, not the ledger.** The scenario
   gate plays with the director's `--settle 1.0`. Commands in order (time, target,
   type, args, deadline, confidence), outcomes as a multiset without times, dispatches and
   non-`update_state` decisions in order, and the memory multiset (`scripts/scenario_trace.py`
   in the suite). Every take must also keep the invariants: each command is listed by its
   decision, has a confidence in [0, 1], is not issued at or past its deadline, and gets exactly
   one outcome; each decision other than a `noop` states its basis (AGENTS.md §4 inv. 9-10,
   ADR-0011). Repeated takes must give the same trace; full-ledger differences are reported, and
   become a failure (`--strict-ledger`) once the race is fixed.

6. **Each repo pins its partner and owns its golden.** PPMA: `ci/suite.ref` + `ci/golden/`. Suite:
   `ci/ppma.ref` (the PPMA *backend* commit, separate from the contracts tag) +
   `scenarios/golden/`. An intended behaviour change re-blesses the golden in the same PR
   (`make scenarios-bless`), so the reviewer sees the trace diff. The nightly also runs PPMA `main`
   × suite `main` against PPMA's golden, to show drift before a pin is bumped.

7. **No real model calls in tiers 1-3** (AGENTS.md §4 inv. 12). Live-model scenario runs join tier
   5 as their own job with a budget once real adapters exist (#79, #89-#91).

8. **A failed night opens one `nightly-failure` issue** (or comments on the open one) with the
   failed jobs, the commit range since the last green nightly and the scenario summaries; the next
   green night closes it.

9. **No LLM reviewer in CI for now.** If one is added later it is advisory (a comment), never a
   required check, and needs its own ADR.

## Consequences

- A PR merges only after a human accepted the exact commit and that commit played full takes
  correctly. Drafts cost nothing.
- A behaviour change shows up as a golden diff in the PR, reviewed like code.
- Cross-repo changes that alter behaviour need the golden of each repo updated with its pin bump.
  Twin PRs for the shared scripts: PPMA first, as for the demo plan.
- Takes cover only the world's beats: user taps in the stage (`input: active` beats) are not
  scripted yet, so the paths after a user's answer are not exercised (follow-up).
- New secret: `SUITE_DEPLOY_KEY` in PPMA (a read-only deploy key on the suite). The suite reuses
  `PPMA_DEPLOY_KEY`. Actions must be allowed for both repos in the organisation.
- Enforced by: `.github/workflows/{ci,hygiene,gate,nightly}.yml`, `scripts/ci_*.py`, the suite's
  `scripts/scenario_*.py` and plan-sync check, and (from 2026-10-16) the `main` ruleset.

## Amendment (2026-10-16, #318)

The fixture backend the scenario gate played is gone (#278), and the demo video it protected is
recorded. Decisions 5 and 6 (settled takes, the trace, `ci/suite.ref` and `ci/golden/`) and the
takes in decision 1's tiers 3 and 5 are withdrawn:

- Tier 3 is gone. `merge-gate` goes green when `ready` is accepted on a head whose tier-1 checks
  pass, and stays green while they do (decision 4 otherwise unchanged; `gate.yml` calls
  `ci_gate.py finish --result success`).
- Tier 5 is tier 1 on `main`; live-model system tests (`@pytest.mark.live`) join it later as their
  own job with a budget (decision 7).
- Behaviour is verified by function (spec `epistemic-core-v0.md` §17): the system and rule tests
  on the fake agent in tier 1, the same flows live by hand. No golden, no partner pin.
- `scripts/ci_*.py` stay byte-identical with the suite's, so `ci_gate.py`'s wording still names a
  scenario gate; the suite's own tier 3 is its decision (ppma-health-suite#169).

## Amendment 2 (Accepted 2026-10-16, owner, #330)

Status: **Accepted** by the owner on 2026-10-16. Moving off the workflows is planned in its own
issue; until that lands, they run as they are.

**Why.** A replayed recording (proposed in #324) breaks on every prompt, rendering or schema
change and never tests real model behaviour, and with a model backend an exact trace is never
reproducible. What the nightly must catch is the live Core throwing, stalling or going silent,
and its model use drifting.

1. **Tier 5 is a live-model soak**, `make soak` (`tests/soak/`), replacing decision 7's "live-model
   scenario runs join tier 5 as their own job with a budget". It imports a light history, then
   posts a fixed set of independent operations in parallel (a diet photo upload, a mail asking
   Sam for tennis on Saturday, a logged 3-hour run) to stand-in apps that answer every command by
   one fixed rule. The driver never branches on PPMA's responses, so the run is trace-flexible.
2. **Pass/fail is only:** an error appeared (an ERROR log line, a failed trigger or ask, a failed
   dispatch, unsettled clock waits); PPMA did not respond (a `user.request` with no command, an
   event with no decision); PPMA went silent at a dead end (no progress while not idle, not idle
   at the end, owed answers left over). Content is never judged.
3. **Metrics are reported and compared with the previous night**, never pass/fail: model calls,
   correction rate (calls minus asks, per ask), retries, failed and empty decisions, asks per
   event. Each has a threshold (`tests/soak/metrics.py`) and breaches are listed in the night's
   JSON report. They are the inputs of a later automatic rollback, which needs its own ADR. No
   dollar cost is measured anywhere; call and token counts are the budget.
4. **The soak records its own answers** (`--inference record`), so a failed night replays locally
   (`--inference replay`). Record/replay is otherwise for demos; no committed cassette is a gate,
   and there is no re-record policy.
5. **Where CI runs.** The whole chain (tiers 1, 3 and 5) moves to a dedicated machine with model
   services. GitHub only triggers it (a webhook or a dispatch event) and receives its commit
   statuses (`check`, `hygiene`, `merge-gate`); there are no GitHub Actions jobs. Decisions 2-4
   (`ready`, the gate from `main`, `merge-gate`) keep their meaning; who posts the status
   changes. Decision 8's `nightly-failure` issue is opened by the dedicated machine.
6. **Until that machine exists**, the soak runs by hand on the owner's MacBook during development.
   Nothing schedules it, and the MacBook's `claude` is not wired into any CI.

**Consequences.**
- `.github/workflows/{ci,hygiene,gate,nightly}.yml` are GitHub Actions jobs. They are retired as
  planned in #342; this amendment changes none of them. `opencode-review.yml` is not part of the
  CI chain: it is the owner's own advisory review (decision 9 unchanged) and stays.
- The chain is meant to run end to end without a person, releases included (version bump,
  CHANGELOG, `contracts-v*` tag); how is settled in #342, since AGENTS.md §6 still has a
  human push the release tag.
- A night costs model calls. The soak is kept small (one history, three operations, two clock
  moves), and its call counts are reported every night.
- Thresholds are first guesses and are tuned on real nights before any rollback reads them.

## Amendment 3 (Accepted 2026-10-17, owner, #440–#443)

Status: **Accepted** by the owner on 2026-10-17, all four points; point 2 without rulesets
until the repository is public (below). Each point is built in its own issue.

**Why.** Since 2026-10-17 the chain runs on hp-laptop (#413, #419; #342 has the details). Tier 1
and `merge-gate` now run on every PR, but the chain still stops at two people-steps: a
maintainer's `ready` and a person merging. Neither holds in practice. Agents act through the
owner's account (#126), so a `ready` cannot say whether a person looked. Meanwhile, PRs merge
whatever `merge-gate` says: #379 and #422 merged with a red `check` on the same day and broke
`main`. The owner wants a chain that runs without a person: tier 1 green and clean AI reviews,
then merge, a nightly live-model soak whose metrics can later decide on a rollback, and automatic
releases. This amendment says how, and what each step replaces.

1. **An automatic route to a green `merge-gate`, next to `ready` (#440).** The `ready` label
   keeps its meaning (decision 2) and stays a route a person can always take. In addition,
   `ci_gate.py` posts `merge-gate` success with no label when all of these hold on the PR's
   current head:
   - tier 1 (`check`, `hygiene`) passed;
   - the OpenCode review of that head says "no blocking findings";
   - no unresolved Codex comment on the head carries a P0 or P1 badge.

   A review counts only if main's `opencode-review.yml` produced it for that head. The gate
   checks the producing run through the API, because a PR can add a workflow that posts a
   look-alike review. A missing, failed, timed-out or outdated review keeps the gate pending
   (fail closed). The automatic route is closed to drafts, to a PR with the `hold` label, and to
   PRs that touch CI-sensitive paths, `docs/adr/` or AGENTS.md §4; those need a person's
   `ready`. This **replaces decision 9** for this repository: the OpenCode review stays outside
   `make check`, but its verdict now gates the automatic route. AGENTS.md invariant 12 is reworded
   to match: no real model calls in tests or in PR CI's checks (`make check`, `hygiene`). The
   OpenCode review is the one model call a PR gets, in its own workflow, as it already was.

2. **Merging is automatic (#441).** A job in the gate workflow (main's code, on a `ppma-gate`
   runner) merges a PR whose head has a green `merge-gate` and contains the current `main`, one
   merge at a time. When eligible PRs are behind `main`, only the oldest is updated
   (`update-branch`), which makes a new head that tier 1 and the review judge again. That is a
   small merge queue. Merges by people cannot be stopped without a ruleset, which this private
   repository on a Free plan cannot have. **Owner's choice: no paid plan.** Until the repository
   goes public, leaving merges to the merger is a convention the team follows (no merging by
   hand on a red or missing `merge-gate`). Rulesets requiring `merge-gate` and up-to-date
   branches (decision 4) are turned on when it goes public, where they are free. Automatic
   revert is not part of this.

3. **The soak runs every night on hp-laptop (#442).** This **replaces Amendment 2 point 6**
   (MacBook, by hand). `nightly.yml` runs `make soak` on `main` at 02:00 Asia/Shanghai on a
   dedicated `ppma-soak` runner. That runner admits only `main`'s `nightly.yml`, enforced by a
   job-started hook like `ppma-gate`'s. The agent is `openai` through the box's model gateway,
   with a model that can see pictures. The MacBook's `claude` stays out of CI. Pass/fail and
   metrics are unchanged (Amendment 2 points 2-3), and a failed night uses decision 8's issue.
   Nights are compared only within the same agent and model, so a model change starts a new
   baseline. A cap on the night's model calls stops a runaway night. Rollback stays out of scope
   and needs its own ADR.

4. **Contracts release themselves from `main` (#443).** This **replaces the human tag push**
   (AGENTS.md §6). After a merge that changed `contracts/src/`, a `ppma-gate` job opens a release
   PR: `breaking.py` decides the bump (breaking → minor in 0.x, additive → patch) and the
   CHANGELOG's `Unreleased` section becomes the version. The automatic route merges that PR.
   Then the job tags the release commit on `main`, builds the package and publishes the GitHub
   Release. The `contracts-v*` tag trigger is removed, and the gate runners admit the release
   only from `main`. This closes the gap that a tag pushed at an unmerged commit runs on a gate
   runner. Suite pin bumps follow once a credential for the suite repo exists (the owner sets it).

**Consequences.**
- No person is needed from "PR ready for review" to "merged" and "released". A person can still
  stop a PR at any point (`hold`, a draft, closing the PR) or take the human route (`ready`).
- The AI review becomes load-bearing. Its misses become merged defects, which tier 1, the
  nightly soak and the `main` watchdog or ruleset must catch. Its noise becomes delay: repeated
  rounds of new mediums (#394) hold nothing back, because only blocking findings close the
  route.
- Every update of a PR's branch re-runs tier 1 (about 2 min) and the review (model calls). The
  one-at-a-time queue keeps that to the PR at the front.
- `scripts/ci_gate.py` stops being byte-identical with ppma-health-suite's copy unless the suite
  adopts the same amendment (ppma-health-suite#178).
- Settled while building: the soak's model and its call cap (#442); the suite credential
  (#443). The release commit lands through a release PR (point 4), not a direct push.

### Amendment 3 as built

- **Point 2 (#441).** The merger is the `merge` job of `gate-queue.yml`, in its own script
  (`scripts/ci_merge.py`, which applies the automatic route's "needs a person" rule from
  `ci_gate.py` without changing that shared script). The queue's front carries the label
  `merge-queue`, so "one at a time" survives between runs: while the front is being judged again no
  other PR is updated. Three things the amendment did not say: (a) a PR that only a person may pass
  (CI-sensitive, ADR or invariant changes) merges with `ready` but is never updated by the merger,
  because an update drops `ready`; it is told to update instead. (b) A branch update or a merge made
  with the workflow's `GITHUB_TOKEN` starts no workflows, so an updated branch would never be judged
  again. Updating therefore needs a token the owner provides (`PPMA_MERGE_TOKEN`, a fine-grained
  token on this repository with read and write on contents, pull requests, issues, actions,
  workflows and commit statuses); without it the merger merges with the workflow token and
  comments once per head on behind PRs. A merge with the workflow token also starts no push workflow
  on `main`, so after such a merge the merger dispatches the contracts release itself (a merge with
  the merge token starts the release's own push trigger). (c) GitHub starts no `pull_request`
  workflow for a PR that conflicts with its base, so such a PR would sit with no tier 1 at all; the
  merger comments once per head asking for `main` to be merged in.
- **Two workflow files (#500).** GitHub lists every job of a PR's `pull_request_target` run on
  the PR, so jobs that only run on other events showed there as skipped checks. `gate.yml` keeps
  only that run (`guard`, with `finish` as its last step); `revoke`, the automatic route and the
  merger are `gate-queue.yml`, whose `workflow_run`, schedule and dispatch runs belong to `main`'s
  commit. The merger now wakes when a Gate run ends (it used to run on the `ready`, `hold` and
  ready-for-review events of that same run). Decision 3 is unchanged: both files run `main`'s
  scripts and no PR code. In the same change a tier-1 run that *starts* stopped waking the queue:
  `revoke` setting the gate pending at every start was two runner jobs per push, nearly always on a
  head whose gate was already pending. Only an unsuccessful end fails the gate now, and the merger
  checks the tier-1 runs on the head itself (with the workflow's token, which can read checks; the
  merge token is not given the Checks permission) before it trusts a green gate, so a re-run or a hygiene
  re-check on a green head holds the merge until it passes. (`ci_gate.py`'s docstring still
  describes the start case; the script is shared with the suite and its `revoke` still handles
  it.)
- **Point 3 (#442).** The `soak` job is in `nightly.yml` but runs only when the owner sets the
  repository variable `SOAK_NIGHTLY=true` (or a dispatch asks for it). As the amendment says, the
  agent is `openai` through the box's model gateway (`SOAK_LLM_BASE_URL`, default
  `http://127.0.0.1:18081/v1`, the csi-relay that also serves the OpenCode reviewer and adds the API
  key), with no `claude` login. The owner may instead point it at the gateway and put
  `PPMA_LLM_API_KEY` in the `ppma-gate` runner's environment; the workflow never sets the key, the
  job inherits it. The model defaults to PPMA's `DEFAULT_LLM_MODEL`; unset, the step warns that the
  night's meal photo then checks no picture path, and the owner sets `SOAK_MODEL` to one that can
  see pictures; another `SOAK_AGENT` without `SOAK_MODEL` fails the step. The first build defaulted to
  `claude-code`, corrected by the owner the same day. Not as the amendment says: the job runs on the
  `ppma-gate` pool until a dedicated `ppma-soak` runner exists (`SOAK_RUNNER` names it then). The
  cap is 300 model calls a night by default (`SOAK_MAX_CALLS`) and counts every attempt at the
  engine edge, under the call policy (failed attempts and retries included): past it every attempt
  is refused as `BudgetExhaustedError`, the soak skips the phases still to come, and its `call_cap`
  check fails the night.
- **Point 4 (#443), first step.** The release runs from `main` with no tag push, but nothing
  opens the release PR yet: a person bumps `contracts/pyproject.toml` and dates the CHANGELOG
  section in an ordinary PR. A PR opened or a branch pushed with the workflow's `GITHUB_TOKEN`
  starts no workflows, so a bot-opened release PR would get neither tier 1 nor the review until a
  credential other than that token exists (the owner sets it, like the suite credential). The
  job releases `main`'s head when its version has no tag, is newer than the newest tag and has a
  dated section (`verify_release.py --plan`); it runs on a push that touches the version or the
  CHANGELOG, on a dispatch (the merger's, after its own merges) and daily, and a released version
  does nothing.

## Amendment 4 (Accepted 2026-10-18, owner, #527)

Status: **Accepted** by the owner on 2026-10-18. Built in the issues listed on #527.

**Why.** Every merge to `main` reaches every install: `scripts/install.sh` fetches `main` by
default, and PPMA's version is `0.0.0`. Now that installs hold real personal data (ADR-0033,
ADR-0035), the owner wants two versions: a **rolling** one that moves with `main`, and a
**stable** one that is tested more and changes on a fixed cadence. Amendment 3 removed people from
the chain, and this amendment keeps it that way. Nothing is run by hand. A person enters only at
the end, to review the evidence and merge one PR. A release nobody merges blocks nothing, because
`main` keeps moving and the next candidate replaces it.

1. **One branch, stable is a tag.** Every PR still merges to `main` (decisions 2–4 and
   Amendment 3 unchanged), so issues close on merge. There is no `develop` branch: GitHub closes
   issues only on merges to the default branch, every change would merge twice, and every job
   here assumes `main`. A stable version is the tag `ppma-vX.Y.Z` on a `main` commit,
   namespaced apart from `contracts-v*`. In 0.x a stable release bumps the minor version and a
   backport bumps the patch. `main` keeps the last released number between releases. A rolling
   install is told apart by its commit, which the installer records. Version-keyed rules
   (ADR-0035's backup across an upgrade, restore refusing a newer backup) therefore act on
   stable versions, not on each commit.

2. **Cadence: every other Friday.** The first release Friday is 2026-10-23, then one every 14
   days. On a release Friday a `ppma-gate` job picks the **candidate**: the newest `main` commit
   whose nightly passed. If no commit qualifies, the job opens a `nightly-failure`-style issue and
   tries again each day until one does. The next release Friday is still 14 days after the scheduled one, not
   after the late release.

3. **Proof is automatic.** A candidate needs all of these, with nothing run by hand:
   - **the nightly**: tier 1 and the soak (Amendment 2 points 2–3, Amendment 3 point 3);
   - **the live system tests** (`tests/live`, `@pytest.mark.live`) in the nightly after the
     soak, on the soak's agent and model and under its call cap. Today they only run on
     `claude-code`, so they must run on the `openai` agent first. Invariant 12 is unchanged: this
     is the nightly on `main`'s code, outside a PR's checks;
   - **an upgrade test** on the release Friday: install the previous `ppma-v*` tag, seed its
     data directory through its API, stop it, start the candidate on the same directory, then
     check that every space recovers, a backup runs, and `ppma restore` of the old version's
     backup works. The first release has no previous tag and skips it.

4. **A bot opens the release PR, and merging it is the release.** With the candidate proved, the
   job opens a PR from a branch at the candidate, or refreshes the open one. The PR sets
   `pyproject.toml`'s version and adds a dated `CHANGELOG.md` section listing the PRs merged since
   the last `ppma-v*` tag, with the night reports, live-test results and upgrade test as the
   evidence. The PR touches only those two files, and its head is the candidate plus that one
   commit. It is opened with `PPMA_MERGE_TOKEN`, because a PR opened with `GITHUB_TOKEN` starts no
   workflows (Amendment 3 as built, point 4). The release PR never takes the automatic route: a
   person's `ready` releases it, like a sensitive path, and the merger then merges it. Once it is
   on `main`, a `ppma-gate` job tags `ppma-vX.Y.Z` at the merge commit and publishes the GitHub
   Release, the same way `release-contracts.yml` releases an untagged version (#443).

5. **Backports, only when needed.** A `release/X.Y` branch is created from `ppma-vX.Y.0` the
   first time a stable version needs a patch. A fix always merges to `main` first, so its issue
   closes there. A person adds the label `backport-X.Y` to the merged PR, and the bot cherry-picks
   it onto `release/X.Y` and opens a backport PR with a version bump. That PR gets tier 1, the
   live tests and the upgrade test from `ppma-vX.Y.(Z)` on its head. `ready` merges it, and the
   tag `ppma-vX.Y.(Z+1)` follows. A cherry-pick that conflicts opens no PR; the bot comments on
   the original PR instead.

6. **Install channels.** `scripts/install.sh` and the desktop app install the newest `ppma-v*`
   tag by default (`PPMA_CHANNEL=stable`). `PPMA_CHANNEL=main` installs the rolling version
   (today's behaviour), and `PPMA_REF` still pins an exact branch or tag. The desktop app updates
   within its channel.

**Consequences.**
- The person's work is one review every two weeks: read the release PR's evidence and add
  `ready`. Everything before it runs without them, and the decision is theirs alone.
- The live tests become part of the nightly and cost model calls every night. They share the
  soak's cap and its comparison rule (same agent and model).
- The upgrade test is the first check that one PPMA version can read another's data directory.
  Schema changes now need a migration that passes it.
- `install.sh`'s default changes from `main` to the newest stable tag once one exists. Until the
  first tag, `stable` falls back to `main` with a warning.
- Not decided here: automatic rollback (still its own ADR), a beta channel, publishing to a
  package index, and signing the desktop app.

### Amendment 4 as built

- **Point 3, live tests (#527).** `tests/live` picks its agent from `PPMA_LIVE_AGENT`
  (`claude-code`, the default by hand, or `openai` through the model gateway). The test names the
  agent to `build()` next to the instance it hands in, so the instance gets what a served agent
  gets: the call policy, the lane's live retry and a cap (`PPMA_LIVE_MAX_CALLS`, per test, every
  attempt counted). The `live` job in `nightly.yml` runs after `soak`, whatever the soak's result,
  on the same runner, agent and model and under the same switch. Its cap is `LIVE_MAX_CALLS` (60
  per test), and its summary joins the night's issue.
- **Points 1, 2 and 4, the release job (#527).** `release-ppma.yml` runs `scripts/ci_release.py`
  through the REST API only (blobs, trees, commits and refs, not git: git to github.com stalls on
  hp-laptop, #518). Not as the amendment says: (a) the candidate is the newest `main` commit with
  one successful Nightly run that actually ran the soak and the live tests (the owner, 2026-10-18;
  a run with the soak switched off proves nothing), not three nights in a row. (b) "A release is
  owed" is read from `main`'s root `CHANGELOG.md`: from a release Friday until a section is dated
  on or after it, so a late release keeps the cadence and a missed day is retried the next. (c)
  The release PR merges like any PR with `ready`, behind `main` or not (Amendment 5). The tag goes
  on the PR's head, the proved candidate plus the bump, so what is tagged is what the nightly ran,
  not the merge commit with whatever else reached `main` meanwhile. (d) The first release
  lists no PRs ("everything on `main`"); the version goes from `0.0.0` to `0.1.0`.
- **Point 3, the upgrade test (#527).** `scripts/ci_upgrade.py`, run by `ci_release.py prepare`
  before it opens or moves the release PR. It fetches the newest `ppma-v*` tag and the candidate
  as API tarballs, gives the candidate the version its release PR sets (so version-keyed rules
  act as they will on the tag), and installs each with `uv sync --frozen --no-dev` in its own
  venv. The old version runs on a fresh data directory on the default path with `--agent fake`
  (no model calls) and its own `HOME`, and is seeded through its HTTP API: three events in each
  of two spaces (`me`, `upgrade`), an import of one file into `me`, a settle, and an automatic
  backup. After it stops, the candidate starts on the same data and backup directories. It
  passes when every event, entry and imported file of the old version's exports is still there,
  each space takes a new event, the candidate backs up and keeps the old version's copy beside
  its own, and `ppma restore` of the old copy into an empty directory works, with the candidate
  started there holding every seeded space again. The result, with the log on a failure, is in
  the release PR's evidence. Not as the amendment says: (a) it runs whenever `prepare` would
  open or move the PR, not only on the release Friday, and a PR already on the candidate is not
  tested again; (b) a failing candidate opens the "release owed" issue with the log and no PR
  (an open release PR stays as it is), and the next day tries again, with no fall back to an
  older candidate; (c) the first release (no tag yet) records it as skipped. A local run on two
  source trees: `python3 -m scripts.ci_upgrade --old DIR --new DIR [--new-version X.Y.Z]`.
- **Point 6, install channels (#527).** `scripts/install.sh` resolves `PPMA_CHANNEL` (`stable`, the
  default, or `main`) before it fetches; `PPMA_REF` and `PPMA_SOURCE` outrank it. `stable` is the
  highest `ppma-vX.Y.Z` (pre-release names ignored), listed with the access the clone uses: `gh
  api` when gh is logged in, else `git ls-remote` over https, then ssh (the repo is private). No
  listing fails the install; an empty one installs `main` with a warning. `desktop.json` records
  `install`: channel, ref, version, commit and time. The installer copies itself into the desktop
  app; the tray shows the version and channel (with the commit off stable) and *Update* re-runs
  that copy, detached, for the same channel. The app does not poll for newer versions; updating is
  the person's click. An install made before channels updates from `main`, which it was on.
- **Review follow-ups (the reviews of #528, #529 and #532).** The release commit also sets the
  root package's version in `uv.lock` (uv records it, so a bump of `pyproject.toml` alone fails
  `uv lock --check`); it touches three files, not two. The release PR is a `release-pr/` branch
  of this repository (a fork's same-named branch is ignored). Release notes page through the
  comparison (an unpaged one stops at 250 commits) and leave out the previous release PR. A
  candidate that adds nothing to the newest tag (every nightly since it failed) opens the
  "release owed" issue. A forced run on a day that already has a dated section owes nothing.
  `prepare` runs after a failed `publish`. Backports (point 5) are not built yet: when they are,
  the merger needs a path for PRs into `release/X.Y` (it merges into `main` only).

## Amendment 5 (Proposed 2026-10-18, #523)

Status: **Proposed** (chosen by the owner on 2026-10-17; accepted when the owner says so). Amends
decision 4 (a green gate on a head behind `main` is stale) and Amendment 3 point 2 (the merger
updates the oldest behind PR).

**Why.** The merger merged only a head that contained the current `main`. After each merge every
other green PR was behind, so it was updated and judged again, one at a time: N green PRs cost
about N²/2 tier-1 runs on the hp-laptop runners, every PR branch was rewritten up to N times, and
updating needed the owner's `PPMA_MERGE_TOKEN`. The rule guards against one thing only: two PRs
that each pass, and that Git merges without a textual conflict, breaking `main` together (one
renames a function, the other adds a call to the old name). A textual conflict needs no rule:
GitHub refuses that merge.

1. **`merge-gate` judges the PR's own change.** `main` moving does not make it stale. The merger
   merges every eligible PR whose head has a green `merge-gate`, oldest first, each pinned to its
   head, whether or not it is up to date with `main`; it never updates a branch. Merges stay
   sequential (one merger run at a time). A PR that an earlier merge put in conflict is refused by
   GitHub, skipped, and told on the next run.
2. **A semantic break is a price the owner accepts for fast, parallel merging.** It is caught
   after the merge, not before: the nightly runs tier 1 on `main` and opens a `nightly-failure`
   issue, the contracts release runs `make check` on `main` before it tags, and a stable
   `ppma-v*` release takes only a commit whose nightly passed (Amendment 4), so a broken `main`
   is not released. A merge with the merge token also runs `check` on the push to `main`.
3. Considered and rejected: a batched merge queue (test `main` + several PRs on a staging branch,
   fast-forward on green, bisect on red; a first draft of #524). It keeps `main` always green, but
   adds a staging branch, batch bookkeeping and bisection to the merger for a failure the owner
   expects to be rare.

**Consequences.**
- One tier-1 run per PR head, never more; a PR's branch is never rewritten by CI, so its review
  and `ready` stay on the head that was judged.
- `main` can be red between a semantic break and its fix (at most until the next nightly reports
  it). Whoever fixes it does so in an ordinary PR.
- `PPMA_MERGE_TOKEN` is only needed for PRs that change `.github/workflows/` (the workflow token
  may not merge those) and to start push workflows on `main`.
- Decision 4's ruleset, when the repository goes public, requires `merge-gate` but not an
  up-to-date branch.

## Amendment 6 (Accepted 2026-10-18, owner, #545)

Amends Amendment 3 point 1 (the automatic route is closed to CI-sensitive paths, `docs/adr/` and
AGENTS.md §4), the merger's rule that such PRs merge only with `ready` (Amendment 3 as built,
Amendment 5), and Amendment 4 point 4 (a person's `ready` on the release PR is the release).

**Why.** The owner wants every gate to progress without a person. The closed paths left a person
in the loop for exactly the PRs agents now write most (CI, ADRs, the release), so the chain
stopped whenever one of them was green.

1. **No path closes the automatic route.** A PR that changes workflows, the Makefile, CI scripts,
   lockfiles, `pyproject.toml`, the OpenCode reviewer, `docs/adr/` or AGENTS.md §4 reaches a green
   `merge-gate` the same way as any other: tier 1 passed on the head, main's OpenCode review of
   that head has no blocking findings, and no unresolved Codex P0/P1 thread. Drafts, `hold`, a
   conflict and a head shared with another open PR still keep it pending. `ci_gate.AUTO_CLOSED`,
   the invariants check and the merger's `person_reason` are removed.
2. **The merger merges what is green.** It no longer asks for `ready` on any PR.
3. **The stable release PR takes the automatic route.** The proof stays (green nightly with the
   soak and the live tests, the upgrade test, the review); merging it is the release, and
   `release-ppma.yml` then tags its head. A person can still stop it with `hold`, or pin it to its
   candidate with `ready` (the release job does not move a release PR carrying `ready`).
4. **`ready` stays an optional route.** A maintainer's `ready` on a green, non-draft head still
   makes `merge-gate` green (decision 2), for a PR the automatic route keeps pending (a review
   that will not come clean, for instance). Agents still never add or remove it.

**What stays guarded.** The gate and the review always run `main`'s code (`pull_request_target`,
fetched scripts), so a PR never judges itself: a change to `ci_gate.py` or the reviewer is judged
by the old rules and applies only to the PRs after it. `hygiene` still flags CI-sensitive files.

**Consequences.**
- Accepted risk: a PR that weakens the gate, the reviewer or an invariant can merge on a model
  review alone, and every later PR is then judged by the weaker rules. Nobody reads it before it
  lands; the owner reads `main`'s history instead.
- A PR changing `.github/workflows/` still needs `PPMA_MERGE_TOKEN` to merge (the workflow token
  may not push workflow changes, Amendment 5); without it the merger comments the refusal and a
  person merges it.
- A stable `ppma-v*` release goes out with no person on the day: the evidence on the release PR
  is the record.
- This amendment's own PR is judged by the rules it replaces, so it needs a person's `ready`.


## Amendment 7 (Owner's direction 2026-10-18/19, #670): answer findings before automatic merge

**Why.** Amendment 3's automatic route checked only the OpenCode verdict ("no blocking
findings"), while AGENTS.md §12 required agents to answer *every* finding. A green review could
contain actionable suggestions, so the merger merged the PR while fixes or replies were being
written. This caused a chain of follow-up PRs (#638, #648, #664, #667, #719, #723, #728). The
owner chose option 1 in #670: the merge condition should follow the review's findings, not just
their severity classification.

1. **Per-finding acknowledgement on the automatic route.** In addition to a clean verdict,
   tier 1, and the existing Codex P0/P1 rule, all `open` IDs in the **authenticated latest
   OpenCode review's structured ledger** must be acknowledged. A finding's inline thread may
   be resolved, or the PR author / repository owner may reply to it. A finding without an inline
   thread can be answered in the PR conversation by a new comment starting `F<n>: <fix or reason>`
   after that review. All findings, including medium suggestions and carried-forward findings,
   participate. Closed entries in the ledger do not block. Missing or malformed finding
   evidence when the review reports findings is fail-closed.
2. **No timer and no silent dismissal.** A suggestion can be declined with a reason; it does
   not require a new code commit. Pushing a fix requires review of the new head. Replies and
   thread resolutions are picked up by the 15-minute sweep (dispatched by the runner's host since
   Amendment 8) or an explicit Gate queue dispatch; do not open a follow-up PR merely because the
   reviewer called it a suggestion.
3. **Security and operational boundaries.** Review provenance is still tied to main's
   successful reviewer workflow and exact head; arbitrary PR text does not clear it. Thread
   root comments must be from the review bot, and replies must come from the PR author or
   repository owner. The optional human `ready` route is unchanged and represents a separate
   maintainer override; agents must not apply it. The merger must still inspect the current
   gate and required checks before merging.

**Verification.** Regression tests cover clean-but-unanswered suggestions, multiple IDs,
inline resolution or eligible reply, review-body-only comments, forged replies, stale comments,
malformed ledgers, and the sweep's transition from pending to success.

### Amendment 7 as built (2026-10-27, #1670)

Points 2 and 3 make the merger, not the gate, the last judge of each head: a check that starts
running again, a relevance judgement that has gone stale, or a finding that arrived after the gate
went green are all facts only the merger reads. Refusing such a PR left a green `merge-gate` on a
PR that no run would merge, and the reason lived only in the Gate queue run's log. As built, a
refusal of a head whose gate reads green posts `merge-gate: pending` with the reason as the
description (`merger: <why>`, so it is visibly the merger's note), once per distinct reason rather
than once per sweep. The merger skips its own `merger: ` statuses when it reads the gate back:
only a gate run can restore the gate, and reading the note as the verdict would deadlock a PR that
an answer to the finding has made mergeable again. The statuses *history* is read for that reason:
the combined status keeps only the latest status per context, where the note replaces the gate's
success, so neither the merger nor the gate's own sweep (whose `gate_description` skips the note
the same way) would ever see the verdict again. A refusal that leaves the head itself unusable
(the PR closed, a new push) posts nothing, because the gate no longer applies to it.

The note is written only where it explains something. It goes on an open PR into `main` at the
commit the run planned for — re-read at the write, since one run visits several PRs — and only
while the gate still reads `success`: once a revoke or a relevance failure has posted its own
verdict, that verdict and its reason are newer and must not be covered by the merger's note. A
status read or write that fails costs the note and nothing else; it is informational, so it must
not skip the run's remaining merges. The write needs `statuses: write` — the merge job's
permission, and a permission `PPMA_MERGE_TOKEN` must also carry. Because only a gate run can
restore the gate, the automatic route's "the verdict is already posted" check reads the newest
status too: while the note is the newest, the verdict is posted again, so a refusal that has
cleared does not leave a stale `pending` with a reason that is no longer true.

## Amendment 8 (Accepted 2026-10-22, #943): the sweep is dispatched by the runner's host

**Why.** Amendment 7 point 2 promised that a reply or a resolved thread is re-evaluated within
15 minutes, but the sweep was GitHub's `schedule` of `gate-queue.yml` (`*/15 * * * *`), and GitHub
runs scheduled workflows best-effort. The observed runs were 23:11, 01:17, 06:32, 13:58, 19:45,
23:18, 01:59 and 07:24 — hours apart. On PR #921 an answer posted at 08:03 UTC left `merge-gate`
pending until a manual dispatch at 09:21. No comment event can wake this route instead:
`pull_request_review_thread` is not an Actions event, and `pull_request_review_comment` loads
workflow code from the PR merge ref, which the `ppma-gate` hook refuses. #986 already added the
safe `issue_comment` path for PR conversation comments.

1. **hp-laptop dispatches the sweep every 15 minutes.** A systemd user timer
   (`tools/ci/gate-sweep.timer`, running `tools/ci/gate-sweep`) issues
   `gh workflow run gate-queue.yml -f sweep=true` from `main`, and the workflow's `auto` job maps
   that input to `ci_gate.py auto --all`. The dispatch still runs main's trusted code at
   `refs/heads/main`, so the `ppma-gate` boundary is unchanged.
2. **One unfinished dispatch at a time.** The script skips a tick while the previous dispatch is
   still queued or running, so a stopped or busy runner cannot accumulate runs; the `auto` job's
   concurrency still cancels an older sweep.
3. **GitHub's `schedule` remains a fallback** for a host without the timer. It is no longer what
   §11 promises: the 15 minutes come from the runner's host.

**Verification.** `tests/ci/test_gate_sweep_timer.py` covers the dispatch command and the units,
`tests/ci/test_workflow_gate_split.py` the `sweep` input and the dispatch conditions; the
acceptance test is a reply on a pending finding turning `merge-gate` green within 15 minutes
without a manual dispatch (issue #943).

**Note (2026-10-23, #1304): the nightly is started by the host too, and a missing night alarms.**
The nightly's own 18:00 UTC `schedule` had the same flaw: every run started about three hours late,
and on 2026-10-22 none ran, which looked exactly like a quiet night. Since a green nightly tags the
next patch version (#1303), a missing night stalls the version silently. The rule of point 1 now
covers the nightly, and points 2 and 3 apply to it as follows:

- **Started from the host.** `tools/ci/nightly-start.timer` (18:00 UTC) runs
  `scripts/ci_nightly_watchdog.py start`, installed as `~/ppma-ci/nightly-watchdog`, which
  dispatches `nightly.yml` from `main` with `night=true` unless tonight's night run already exists
  (created since tonight's 18:00 UTC slot, less an hour). A night run is titled `Nightly` and
  follows `SOAK_NIGHTLY`; a hand run is `Nightly (by hand)` and follows only its `soak` input.
- **Once a night.** `nightly.yml` keeps its 18:00 UTC `schedule` as the fallback starter, so the
  nightly keeps running on a host without the timer. A scheduled run's first job, `night`
  (`ci_nightly_watchdog.py guard`), cancels the run when another night run exists for tonight
  that was not itself cancelled or skipped (the concurrency group cancels a pending run);
  every other job waits for it and skips after the cancel, and a cancelled run is no completed
  night for the watchdog. Whichever starter comes first runs the night. The guard fails open: an
  error lets the run go ahead, since a double night beats none.
- **A missing night is an issue.** `tools/ci/nightly-watchdog.timer` runs `check` every hour on the
  host itself, so a stopped runner or a dropped schedule still reaches it (`nightly-watch.yml`'s
  schedule at 23:30 UTC is its fallback). When no night run ran to the end on `main` in the last 26 hours (a
  cancelled or skipped run does not count) and none created in the last 12 hours, a night's longest
  plausible run, is queued or running, it opens one `Nightly missing (YYYY-MM-DD)` issue
  (`source/nightly`, `type/ci`, `priority/high`) naming the last run and the expected night, or
  comments once per further missed night on the open one. Only the next completed night closes it,
  not one that merely started, so a nightly that starts every night and never finishes still
  alarms. The timer and the fallback share no lock, so both can open one within seconds: `check`
  closes the duplicates it finds, keeping the lowest number, and a write whose response was lost
  is never repeated — the state is re-read instead (#1312).
- **Install.** `sh tools/ci/install-nightly-timers` from a checkout of `main` copies the script,
  the units and main's `gate-job-started` hook (which admits `nightly-watch.yml`) to hp-laptop
  over ssh. Until then `nightly.yml`'s schedule starts the night as before, best-effort, and the
  fallback check is refused by the installed hook, so a missed night alarms only after the install.

`tests/ci/test_ci_nightly_watchdog.py` covers the decisions offline (a night inside the window,
none, an open issue, a run in progress, a stuck nightly, a hand run, a second starter, the guard),
the units and the trigger.

## Amendment 9 (Accepted 2026-10-22, #943): a conversation answer wakes any finding

**Why.** Amendment 7 point 1 let a finding be answered in its inline thread, and a finding with no
inline thread by a PR conversation comment. Inline replies do not run trusted main code
(Amendment 8), so an author who did the first waited for the sweep: on #921 an answer at 08:03 UTC
left `merge-gate` pending until a manual dispatch at 09:21. The route that does wake the gate,
#986's `issue_comment` path, was described only for findings without a thread, and the gate's own
pending text asked for "the fix or reason" without naming that route, so the instruction led
authors to the slow path.

1. **Any open finding may be answered by a PR conversation comment** starting with its ID,
   `F2: <fix or reason>`, not only one without an inline thread. The actor and freshness rules of
   Amendment 7 point 3 are unchanged: the PR author or the repository owner, on a comment posted
   after the review that lists the finding.
2. **A conversation comment is the immediate route.** Its `issue_comment` event wakes the
   automatic route directly (#986). An inline reply or a resolved thread stays valid evidence and
   is picked up by the 15-minute sweep (Amendment 8); nothing about the ledger changes.
3. **The pending status names it.** `review_finding_problems` keeps the IDs and the instruction
   inside the 140-character status description, so the action an author reads first is the one
   that re-evaluates without waiting for the sweep.

**Verification.** `tests/ci/test_ci_gate_auto.py` covers an inline finding answered in the
conversation and the status text's wording and length, beside the existing untrusted-actor,
stale-comment and malformed-ledger cases.

## Amendment 10 (Accepted 2026-10-20, owner, #594): the nightly files findings, and they never gate

**Why.** The first scheduled nightly ran green (#330), and reading its output by hand still turned
up real problems (#595, #596). A passing night can hide a wrong command, a lost item or a notice
whose body is the model's reasoning. The nightly publishes its report and logs (#900), so it can
read them itself.

1. **A findings step after the report.** One model call on the soak runner reads the night's soak
   report, `soak.log` and `live.log` (with the live tests' `explain` texts) and lists anything that
   looks wrong although every check passed. It runs on `main`'s code, outside a PR's checks, so
   invariant 12 does not apply.
2. **Each finding is an issue.** A `source/nightly` issue with `type/*` and `priority/*` labels
   (no new label), carrying a severity (`critical`, `high`, `medium`, `low`), the evidence (log
   lines or report fields) and a fingerprint of the operation, symptom and file. A fingerprint
   seen again comments on its open issue instead of opening another; at most about five new issues
   a night. `critical`/`high` must cite a concrete symptom (a failed ask, a wrong or unsafe
   command, a privacy hold or leak, or lost data), otherwise the finding is at most `medium`. A
   finding a test could catch names the assertion to add.
3. **Findings never gate a release** (the owner, 2026-10-19; replaces the earlier gating
   proposal). Only a nightly *job failure* keeps a commit from being a release candidate
   (Amendment 4). A finding changes nothing about whether the night is green, whatever its
   severity; severity ranks the issues. The step fails soft: every failure -- no artifacts, a
   gateway error, an unparseable answer, a GitHub API error -- is a `::warning::` and a run-summary
   line, never a red job. It sits behind the repository variable `FINDINGS_NIGHTLY`, off by
   default; only the owner turns it on.
4. **Not proposed.** Automatic reverts on `main` and release gating by findings: model-judged
   severity is too noisy to undo merged work or hold a release on its own.

**Verification.** `tests/ci/test_ci_nightly_findings.py` covers the fingerprint and dedupe, the
severity-without-evidence downgrade, the five-issue cap, the fixed labels and fail-soft paths, and
the workflow's switch and ordering. The acceptance test is the first nights the owner reads: are
the filed findings real, ranked sensibly, not duplicated, under the cap?

## Amendment 11 (Accepted 2026-10-22, owner, #1163): tier 1 runs on a model-free second host

**Why.** Hosted runners are still billing-blocked (#342), so tier 1 has been a single self-hosted
bridge on hp-laptop. A second host, `ppma-ci-cn` (113.44.239.137, 32 cores), carries the same
toolchain and can take the model-free work while hp-laptop keeps the jobs that reach the model
gateway. Invariant 12 already says `make check` and `hygiene` make no real model call, so they are
the tier that can move without a credential.

1. **`check` and `hygiene` run on `[self-hosted, ppma-ci-cn]`.** The nightly's `check` job reuses
   `ci.yml` through `workflow_call`, so it follows the same label. The soak, live, review, gate,
   status and manual perf jobs keep their labels (`ppma-gate`, `opencode-review`, `ppma-ci`); no
   job lists both pools.
2. **The CN host runs PR code and holds no model credential.** It gets the job's read-only
   `github.token` and the runner's own registration, nothing else; jobs run as the unprivileged
   `ppma-ci` account, as on hp-laptop.
3. **GitHub connects outward; nothing connects in.** A self-hosted runner registers with a
   single-use registration token and then polls GitHub over HTTPS with its own OAuth token. GitHub
   never opens a connection to the host, and the runner needs no inbound SSH; administrative SSH
   access is separate and key-based (owner's direction, 2026-10-22).
4. **No fallback.** While the CN runner is offline a tier-1 job queues; it does not move to
   hp-laptop. The nightly's green status therefore depends on that host being up, the same rule the
   other pools already have.
5. **Acceptance.** A normal PR's `check` and `hygiene` land on `ppma-ci-cn` and pass; `main` stays
   green; `soak`, `live`, the review and the gate are untouched.

**Verification.** `tests/ci/test_ci_hosts.py` reads each workflow and checks the labels per job:
tier 1 on the CN pool, the model pools unchanged, the nightly's `check` reusing `ci.yml` rather
than pinning a pool, and no job listing both pools.

## Amendment 12 (Accepted 2026-10-22, owner, #1163): one pool per stage, six runners each

**Why.** With a single shared `ppma-ci-cn` label, a slow `check` and a quick `hygiene` competed for
the same workers, so a burst of pull requests queued hygiene behind tests. The owner asked for six
runners per stage on the CN host.

1. **`check` and `hygiene` get their own pools.** `ci.yml`'s `check` runs on
   `[self-hosted, ppma-ci-cn-check]`; `hygiene.yml`'s `hygiene` runs on
   `[self-hosted, ppma-ci-cn-hygiene]`. The nightly's `check` call follows `ci.yml`.
2. **Six instances per pool.** The CN host runs `ppma-ci-cn-check-01`…`-06` and
   `ppma-ci-cn-hygiene-01`…`-06`, each in its own runner directory under a systemd template
   instance, so either stage can saturate six jobs without waiting on the other.
3. **The common label stays for the changeover.** Every instance also carries `ppma-ci-cn`, so a
   run whose workflow still targets the old label (or an operator pinning it) still finds a runner
   on the same host. It reaches no model pool.
4. **Unchanged.** Model credentials, the model pools, and Amendment 11's no-fallback rule.

**Verification.** `tests/ci/test_ci_hosts.py` checks the label of each tier-1 job, that no other job
joins a CN pool, and that the model pools are untouched.

## Amendment 13 (Proposed 2026-10-23, #1262): every `main` commit has a build version

Status: **Proposed**; the owner accepts it. **Its format and point 4 are superseded by
Amendment 14** (#1303, the same day): read the rule below as history. The format is the owner's
decision of 2026-10-23 (#1262). Amends Amendment 4 point 1 ("a backport bumps the patch", "`main` keeps the last
released number between releases") and retires point 5 (backports) for 0.x. Background on SemVer,
PEP 440 and pre-releases: #1262, "Background for the team: how version numbers work".

**Why.** Between stable releases `main` had no version of its own: `pyproject.toml` kept the last
released number, and a rolling install was told apart only by its commit. With dozens to hundreds
of merges a day the owner wants every build to carry a number that keeps growing, so "which PPMA
is this?" has a one-glance answer (the tray, `ppma --version`, `/_local/status`, bug reports,
backups and exports). Merges must stay parallel: the merger merges out-of-date PRs (Amendment 5),
so nothing a PR carries may depend on which PRs merged before it.

1. **The rule.** A `main` commit's build is a **dev build of the next release**,
   `X.(Y+1).0.devN` (PEP 440):
   - `X.Y` is that of the newest stable tag `ppma-vX.Y.0` that is an ancestor of the commit, and
     `0.0` before the first one (so builds before it are `0.1.0.devN`). Patch tags are no base.
   - `N` is the number of commits since that tag: `git rev-list --count ppma-vX.Y.0..<sha>`, the
     same number as the REST compare API's `ahead_by` (`GET /repos/{repo}/compare/ppma-vX.Y.0...<sha>`).
     Before the first tag it is every commit the commit reaches (`git rev-list --count <sha>`).
     The tagged commit itself is the release, `X.Y.0`.
   - `N` is unique per `main` commit and strictly increasing along `main`. It grows by each
     merge's commit count, not by exactly one. PEP 440 sorts the builds where they really sit:
     `0.1.0 < 0.2.0.dev1 < 0.2.0.dev137 < 0.2.0`.
   - A dev checkout with local edits to tracked files is `0.2.0.dev137+dirty`; a source whose
     history PPMA cannot read is `<floor>+unknown`, the floor being `pyproject.toml`'s version.
2. **No PR names its version.** A PR never edits `version =`, carries no version label and waits for
   no other PR. The number is a pure function of a commit and the tags: no counter file, no state,
   no commit-back. The one moment it moves for a fixed commit is when a stable tag appears: the
   release PR's merge commit reads as a dev build of that release until the release job tags its
   head, then as a dev build of the next.
3. **Stable releases are unchanged** (Amendment 4 points 2–4, 6): the release PR bumps the minor in
   0.x and sets `pyproject.toml`'s version, which stays the floor `X.Y.0` and is edited by nothing
   else; the tag `ppma-vX.Y.0` goes on its head, and `N` restarts there. Its notes name the dev
   builds they cover (`0.2.0.dev1` → `0.2.0.devN` for `0.2.0`).
4. **The patch number stays free; no backports in 0.x.** Amendment 4's "a backport bumps the patch"
   and point 5 are retired until 1.0: a fix goes forward into the next build (rolling) or the next
   stable release. After 1.0 the patch is for real fix releases; the 1.0 promise is #1263.
5. **Where it is computed.** `ppma.common.version` holds the one rule, standard library only, with
   the format in one function (`compose`): from git in a checkout with its history, from the
   compare API for a commit without one (the installer's shallow clone; CI that fetches no git,
   #518). `scripts/install.sh` records it as `version` in `desktop.json` and in the tool
   environment's `install.json`; the running PPMA reads that record, then its own checkout's git,
   then the installed floor `+unknown`. A stable install of `ppma-vX.Y.Z` is that version without
   asking anyone.
6. **Version-keyed rules act on builds.** ADR-0035's backup keeps the copy the previous version made
   after a version change, and restore refuses a backup from a newer version: both now compare
   builds in PEP 440 order (a dev build before its release, then by `N`), so a rolling update is
   an upgrade like a release (Amendment 4 point 1 said they acted on stable versions only). The
   connectors download from a release only when the install is that release's tag (#543),
   unchanged.

**Rejected: `0.Y.N`** (the build as a patch of the last release). Simpler to read, but a patch
number promises "fixes only", and a `main` build after `0.1.0` also carries new features, so
`0.1.137` would claim something untrue and leave no patch number for real fix releases.
setuptools-scm, the usual tool for git-derived Python versions, uses the dev-build form.

**Rejected: exactly +1 per merge** (`git rev-list --first-parent --count`). It needs git history,
and the compare API cannot count first-parent commits; hp-laptop's CI fetches no git (#518). The
other way to get it is a post-merge job on `ppma-gate` that records `N` per merge commit,
serialized by a concurrency group after the merge: PRs would still never wait, but the version
would become state with a write per merge, a job that can fail or lag, and a record to back up.
The stateless count needs none of that and is as unique and as monotonic; the step size carries
no meaning.

**Consequences.**
- Every place PPMA names its version shows the build: `ppma --version`, `/_local/status`
  (`version`), the tray (from `desktop.json`), provenance (`Source.app_version`), backup and
  export manifests.
- A dev checkout counts its own local tags; one without `ppma-v*` tags fetched reads `0.1.0.devN`.
- `scripts/install.ps1` recorded the floor on Windows, and the installed PPMA there read
  `+unknown`; #1315 makes it record the build version and the `install.json` record too.

## Amendment 14 (Proposed 2026-10-23, #1303): the patch number belongs to the nightly

Status: **Proposed**; the owner accepts it. The rule is the owner's decision of 2026-10-23
(#1303), part of the three-cadence plan (#1284: nightly, weekly rollback checkpoints, biweekly
stable releases); this amendment is the nightly step only. It **supersedes Amendment 13's
format** (`X.(Y+1).0.devN` counted from the newest stable tag) and its point 4 (the patch number
stays free); the rest of Amendment 13 stands: the number is a pure function of a commit and the
tags, no PR names it, `ppma.common.version` computes it from git or the compare API, and
version-keyed rules compare builds in PEP 440 order. Amends Amendment 4 point 1 ("a stable
version is the tag `ppma-vX.Y.Z`").

**Why.** Under Amendment 13 the patch number was unused until 1.0, and a build's number said
nothing about whether it had passed the nightly. The owner wants each build that passes the full
nightly to be a real, tagged version that a person can install and name, the merges between two
nightlies to read as dev builds of the next one, and a stable release to be recognisable from its
number alone.

1. **The rule.**

   | Event | Version | Where it lives |
   |---|---|---|
   | Biweekly stable release | `X.Y.0` (`Y+1`; the patch and `devN` back to 0) | tag `ppma-vX.Y.0` + GitHub Release (the release PR, Amendment 4) |
   | Merge to `main` | `X.Y.(Z+1).devN` | computed: `N` = commits since the newest ancestor `ppma-v*` tag, stable or nightly (merges into `main` since Amendment 15) |
   | Full nightly passes on a `main` commit | `X.Y.(Z+1)` | tag `ppma-vX.Y.(Z+1)` on that commit, created by the nightly |
   | Nightly fails or does not run | unchanged; `devN` keeps growing | the nightly issue, and #1304's alarm |

   Worked example: `0.1.0` → merge `0.1.1.dev1` → … `0.1.1.dev123` → green nightly `0.1.1` →
   merge `0.1.2.dev1` → red nightly (still `0.1.2.devN`) → green nightly `0.1.2` → biweekly
   release `0.2.0`. PEP 440 order:
   `0.1.0 < 0.1.1.dev1 < 0.1.1.dev123 < 0.1.1 < 0.1.2.dev1 < 0.1.2 < 0.2.0`. A large `devN`
   is itself a signal: the nightly has been red for a while. A tagged commit reads its tag's
   version; a dev checkout with local edits is `…+dirty`; with no tag at all a commit is
   `0.0.1.devN`.
2. **Stable means `X.Y.0`, and only that.** A `ppma-vX.Y.Z` tag with `Z > 0` is a nightly build,
   never a stable one. Everything that chooses a stable version reads `X.Y.0` tags only:
   `scripts/install.sh`'s and `scripts/install.ps1`'s `stable` channel, `scripts/ci_release.py`
   (the newest release, the next version, the upgrade test's previous version, the release
   notes' range; `publish` refuses an `X.Y.Z` with `Z > 0`), and `scripts/ci_connectors.py`. The
   patch-means-fixes-only convention is set aside until 1.0 (owner; revisit then, #1263); there
   are still no backports in 0.x.
3. **The nightly tags.** A final `nightly.yml` job, `tag`, on a `ppma-gate` runner with
   `contents: write`, runs `scripts/ci_nightly_tag.py` through the REST API (no git, #518). It
   creates `ppma-vX.Y.(Z+1)`, the newest tag's next patch, on the run's commit only when the run is
   on `main`, every job it needs succeeded, the soak and the live tests ran and passed (the same
   proof as a release candidate; a night with the soak off is partial), the commit has no
   `ppma-v*` tag yet, and the newest `ppma-v*` tag is an ancestor of the commit (compare status
   `ahead`; a stale run, `behind` or `diverged`, tags nothing). It creates a tag once and never
   moves one. It is `continue-on-error`, so a failed tag call never makes the run unsuccessful
   and costs the release job no candidate. A nightly is a tag with no GitHub Release.
4. **A nightly channel.** `PPMA_CHANNEL=nightly` installs the newest `ppma-vX.Y.Z` tag (a stable
   release when it is the newest); `stable` stays the default and `main` stays rolling. The
   desktop tray updates within the channel. *(Superseded by Amendment 19, #1962.)*
5. **Connectors download only on stable.** Signed connectors are attached to stable releases
   only. A nightly install offers the connector wheels it ships and no download: a nightly has
   no GitHub Release, and its base stable release's index is signed for that release's PPMA
   version, so it would never verify (`ppma_bridge.connector_download.release_of` returns no
   release for `Z > 0`). It is never offered a download that does not exist.
   *(Superseded by Amendment 19, #1962.)*
6. **Release notes name the nightlies.** A stable release's notes say which nightlies it covers
   (`0.1.1` → `0.1.N`, then the dev builds after the last when the candidate itself is untagged),
   or, with no nightly since the last stable tag, its dev builds `X.Y.1.dev1` → `X.Y.1.devN`.

**Rejected: `0.Y.N` per merge** (every merge a patch). It misuses the patch: thousands of
patches a month, none of them proved, and nothing left to mark a build that passed the nightly.

**Rejected: `X.(Y+1).0.devN+M`** with a local segment for the nightly. It keeps Amendment 13's
dev builds and marks proved ones locally, but leaves `Z` unused, a local segment is not
installable from an index and is ignored in ordering, and the nightly would still have no
version of its own.

**Consequences.**
- After a green nightly, `ppma --version` on the tagged commit is `X.Y.(Z+1)`, and the next merge
  reads `X.Y.(Z+2).dev1`; until the nightly tags, the same commit reads `X.Y.(Z+1).devN`, the one
  moment a fixed commit's number changes besides a stable tag.
- The first nightly tag can only be verified after the first green full nightly with this job
  on `main`.
- `scripts/install.ps1` now records the build version too (#1315): it asks the same
  `common.version` rule `install.sh` asks and writes the tool environment's `install.json`, so a
  Windows install of `ppma-vX.Y.Z` reads `X.Y.Z` there as well, and one whose history is out of
  reach reads `<floor>+unknown` as on the other platforms.
- Both installers take a `ppma-vX.Y.Z` tag as its own version when the module cannot run
  (#1559 F1, Amendment 13 point 5): a tag from before `common.version` — the current stable
  `ppma-v0.1.0` is one — has no module to ask, and reading its `<floor>+unknown` would name a
  build PEP 440 orders above the release it is.

## Amendment 15 (Proposed 2026-10-24, #1337): `devN` counts merges into `main`

Status: **Proposed**; the owner accepts it. The count is the owner's decision of 2026-10-24
(#1337). It **supersedes how Amendment 13 point 1 counts `N`** (every commit since the tag, the
compare API's `ahead_by`) and its "Rejected: exactly +1 per merge"; the rest of Amendments 13 and
14 stands.

**Why.** One day after `ppma-v0.1.0`, `main @ 7bdce94` read `0.1.1.dev1028`, and only 175 merges
had landed. Two effects compound:

- A merge brought every commit of its PR branch. A PR with eight commits moved `N` by nine, so
  the number said nothing a person could check against the merges they saw.
- A stable tag sits on its release PR's own commit, on top of the proved candidate, which can be
  days older than the release merge (Amendment 4: the newest commit with a green full nightly).
  `ppma-v0.1.0` (`ce5d8aa`) sits on main as of 2026-10-21 03:10 +0800, so everything merged
  since then counted, with all of its PR commits.

Amendment 13 rejected the first-parent count because the compare API cannot count first
parents. It does not need to: the compare response lists the range's commits with their parents,
so a client walks first parents from the head commit through them. That is paged (100 commits a
page), but the range only runs back to the newest tag, which a green nightly moves forward every
night.

1. **The rule.** `N` = merges into `main` since the newest ancestor `ppma-v*` tag:
   `git rev-list --first-parent --count ppma-vX.Y.Z..<sha>`. A PR's own commits never count; a
   direct push to `main` counts as one. Before any tag, `N` is the first-parent length of the
   history. A tag on a release branch counts from the candidate it was cut from, because the
   candidate's code is what the release ships: the merges between the candidate and the release
   merge are not in the release.
2. **Through the API** (#518): the compare response for `ppma-vX.Y.Z...<sha>`, all of its pages,
   walked from `head_commit` along first parents until the chain leaves the range
   (`ppma.common.version.first_parent_count`). Before any tag, the commits list of `<sha>`, walked
   the same way. It fails closed: a list that is shorter than the compare's `total_commits` or
   lacks `<sha>`, or a range over 10,000 commits, gives no API version (`+unknown`), never a
   short count. A nightly tag keeps the range to a day.
3. **Release notes** name their dev builds with the same `N` (`scripts/ci_release.py` keeps a copy
   of the walk, since the release job fetches only its scripts; a test holds the two to one
   answer).

**Consequences.**
- `N` grows by exactly one per merge into `main` and is still a pure function of a commit and
  the tags: same answer from git and from the API, no state.
- The number changes once for every build after the last tag: `main @ 7bdce94` is
  `0.1.1.dev175`, not `0.1.1.dev1028`. PEP 440 then puts a new build below an older install that
  recorded the old count (for example, `0.1.1.dev180 < 0.1.1.dev1028`). ADR-0035's version-keyed
  backup rule and restore guard compare builds, so until the next tag a restore can refuse a
  backup made by an older-count build as "newer"; the first green nightly tag (`0.1.1`) ends it.

## Amendment 16 (Proposed 2026-10-26, #1283): the three cadences are decided; no new gate runs yet

Status: **Proposed**; the owner decided D1–D11 on 2026-10-26 (#1283). The policy text is
`docs/specs/regression-scenarios.md` §13, and §13.1 states the promotion matrix this amendment
refers to. This amendment records the decisions in the ADR and names the earlier points they
change. It enables nothing by itself: no weekly or biweekly workflow, gate, checkpoint or tag
exists yet, and the report-only `scripts/ci_cadence.py` slice authorizes nothing.

**Why.** Amendment 4 built one release every other Friday from the newest `main` commit whose
nightly passed, and Amendments 14–15 fixed what a green nightly tags. The middle cadence — a
weekly rollback checkpoint — and the release-week freeze, manual acceptance and skip policy were
left open in #1283. The owner has now settled them, so the ADR must say what the accepted policy
changes before any linked implementation starts.

1. **Tuesday anchor (D11).** The weekly runs every Tuesday night, after that night's nightly, on
   the latest green nightly SHA, and tags the immutable checkpoint `weekly-YYYY-MM-DD`. In a
   release week the automated biweekly runs that same Tuesday night on that day's green nightly —
   the **frozen candidate** — and replaces the weekly. Wednesday and Thursday are for fixes and
   the Windows sign-offs; Thursday stamps PASS or FAIL; Friday's release PR cuts `X.(Y+1).0`, or
   the release is skipped. This **amends Amendment 4 point 2's candidate choice for a release
   week**: the candidate is not "the newest `main` commit whose nightly passed" on the release
   day, but the Tuesday candidate. `scripts/ci_release.py` reads that freeze since #1284:
   `prepare` takes the SHA from the newest `biweekly-candidate-YYYY-MM-DD` tag (its annotated
   message is the canonical manifest, so the SHA, cutoff and pins are read from the ref alone),
   requires `ci_cadence.release_evidence` to PASS for it, and otherwise reports the decision on
   the owed issue and opens no PR and no tag. The newest-green-nightly search is gone, and
   `publish` refuses a release PR whose head is not a frozen candidate plus one commit. The
   freeze writer now has its approved caller (#1284): `.github/workflows/biweekly-candidate.yml`
   observes a completed Cadence evidence run, and
   `scripts/ci_cadence_candidate_freeze.py` re-authenticates the Nightly through the Actions API
   before `create_biweekly_candidate` writes the one immutable annotated tag. It is create-only
   and runs on `main` only; a Weekly Tuesday, a manual dispatch and an unapproved run write
   nothing. The matrix rows and sign-off reader is still #1288's, so a release reports BLOCKED
   until it lands.
2. **Immutable checkpoints and the frozen candidate.** A weekly green tags
   `weekly-YYYY-MM-DD`; a green biweekly replaces that week's weekly and also tags the checkpoint.
   A release-week candidate has an immutable freeze record (SHA, case, fixture and model pins,
   cutoff). After the Tuesday cutoff an ordinary merge to `main` does not enter the frozen
   candidate and waits for the next release. A Wednesday or Thursday **candidate fix** is allowed
   as a **new** SHA with its own freeze record and a fresh full proof; ordinary merges are never
   substituted into the candidate, and no fix repoints an existing checkpoint, tag or freeze
   record. Friday's release PR (the candidate plus its version commit) is exempt from the cutoff.
3. **Pass bars, repeats and budgets (D3–D8).** The nightly floor is one case and at most one soft
   retry. The weekly runs every selected case — active, probation, and quarantined ones, which run
   but count only once their date has passed — with three repeats under a hard `WEEKLY_MAX_CALLS`
   cap (starting near 1,500), and passes with ≥1 counted case while reporting the rate and warning
   below 2/3; probation cases run there and are promoted by the run's PR once they pass on the
   run's exact SHA and current `case_hash`, whatever the checkpoint's verdict — a stale pass
   promotes nothing (spec §7.1, §10). The biweekly needs ≥2/3 per required row. The nightly live
   budget is 300 calls and 45 minutes. Fake-profile cases run in their own parallel job under their
   own minute cap, outside the live budget. A provider `budget_exceeded` is BLOCKED
   (infrastructure), never PASS. New or changed cases start in probation and count after one
   weekly in which they passed — the run's own verdict does not gate that promotion PR (§10) — or
   one PASS sign-off for a manual case; quarantine needs an owner, a reason and at most 14 days,
   after which the case counts again. A hard-invariant failure overrides every vote, however the
   repeats or the judge voted (spec §8.1).
4. **Human acceptance, Windows first (D1, D10).** Biweekly manual rows are separate required
   sign-offs on the exact candidate SHA, carrying the `case_hash`, platform, backend, agent,
   model and tester; they are not votes. Desktop, installer and upgrade checks are `case.md`
   checklists signed off by the assigned Windows tester, collected Wednesday and Thursday. A
   missing, stale or failing required sign-off means no release that Friday. macOS rows,
   including macOS-only features such as EventKit, are optional and never block a release (D10).
   This **amends
   Amendment 4 point 3's "nothing run by hand"**: the automatic proofs remain required, and the
   manual acceptance is added on top for those rows.
5. **Findings stay advisory (Amendment 10 unchanged).** An LLM narrative finding never vetoes a
   nightly tag, a checkpoint or a release. Only a deterministic, evidence-backed hard invariant
   fails a run. The twelve invariants D9 adds to `default` are report-only for their first week of
   real runs, then hard.
6. **Tags remain earned by an exact SHA.** Nightly tags stay Amendment 14's `X.Y.(Z+1)`, weekly
   checkpoints are `weekly-YYYY-MM-DD`, and a written candidate freeze record is immutable. The
   stable route is unchanged: the release PR merges behind `merge-gate` and the `ppma-vX.Y.0` tag
   follows its head (Amendment 4). No report-only decision grants a tag.
7. **Not enabled, and delegated.** #1285 (reservoir), #1286 (votes and judge), #1287 (baselines),
   #1284 (cadence orchestration) and #1288 (platform matrix and sign-off) own the build. Until
   each lands and proves green, the current nightly, release job and PR gates are unchanged.
   D2 (the feature-gate escape hatch needs a maintainer's approving review) is #1292's to turn
   from warning into a block. Performance thresholds remain undecided and report-only until
   #1287 supplies comparable baselines; a later owner-approved threshold may block, but nothing
   blocks now.
   The one exception is the release job: since 2026-10-29 `prepare` names only the frozen
   candidate and needs its evidence (#1284), so a release week with no freeze or no matrix
   skips the Friday instead of releasing the newest green build.

**Consequences.**
- A release week no longer picks up a green merge made after the Tuesday freeze; that merge waits
  for the next release. A candidate that cannot be proved, or whose required Windows sign-off is
  missing, skips the Friday rather than being promoted.
- A second tag namespace exists to roll back to, and a checkpoint is never repointed.
- Fixing a candidate after the freeze costs a full proof on the new SHA, not an incremental check.
- Nothing changes in CI until #1284 wires the state machine in; this amendment only aligns the
  ADR with the policy the owner accepted.

## Amendment 17 (Proposed 2026-10-27, #1553, #1293): the GUI browser lane runs on the CN pool

Status: **Proposed**; needs the owner's acceptance. It records what #1553 had to change to run
the pinned browser at all. Until the owner accepts it, Amendment 12's "no other job joins a CN
pool" no longer holds literally: `tests/ci/test_ci_hosts.py` lists this one exception and pins
its trust boundary in its own test.

**Why.** #1293's browser lane pins Playwright 1.57.0 and therefore Chromium 1200. That build
publishes no `ubuntu26.04-x64` archive, which is the `ppma-gate` host's distribution, and the
hosted minutes that would supply `ubuntu-24.04` are billing-blocked (#342, #1545). Nightly run
`40316116551` failed at `playwright install chromium` for exactly that reason, and the 2026-10-26
validation dispatch `40367573273` on `hp-laptop-ppma-gate-2` failed at `Set up runner` before any
step. The CN host accepts the browser — Playwright falls back to its generic
`chromium-linux.zip` — once the host carries the browser's shared libraries, a one-time root
install there (docs/specs/gui-browser-checks.md, "Runner platform").

1. **`gui-report.yml` runs on `[self-hosted, ppma-ci-cn-check]`**, both its `admission` and its
   `report` job. This is the one exception to Amendment 12's verification clause; no other job
   joins a CN pool, and no job lists both pools.
2. **The trust boundary is unchanged.** The lane accepts only `refs/heads/main`, fetches `main`'s
   exact `GITHUB_SHA` tree through the API, asks for `contents: read`, holds no model credential,
   has no `pull_request`/`pull_request_target` trigger and never checks out an event ref. It
   therefore brings the pool no privilege the pool does not already have: under Amendment 11
   point 2 the CN host already runs PR-controlled code as the unprivileged `ppma-ci` user.
3. **The browser's system libraries are host state, not workflow state.** `--with-deps` is not
   used — the host is EulerOS with `dnf`, not `apt` — so the packages are installed once as root
   and recorded in the spec. The browser download itself stays in the job's `$RUNNER_TEMP`.
4. **Acceptance.** A dispatch of `gui-report.yml` on `main` lands on a CN runner, downloads the
   pinned Chromium and produces the SHA-bound EN/ZH artifact. **Met on 2026-10-27**: run
   [40377307929](https://github.com/Jianyu010/PPMA/actions/runs/40377307929) on `main` at
   `4604498b` succeeded end to end — `admission` on `ppma-ci-cn-check-06`, `report` on
   `ppma-ci-cn-check-05` — with both cases `PASS` in `en`/`zh` normal, their `en`/`zh`
   broken-route runs in the expected `FAIL` state, and `verified: true` on all eight rows
   (docs/specs/gui-browser-checks.md, "First CN-pool execution"). What remains Proposed is the
   *policy* — that this lane, alone among main-only jobs, may share a CN pool — not the plumbing.

**Consequences.** The GUI lane shares the six stage runners, and its ~172 MB browser download can
delay a PR's `check` while it runs; the alternative was no browser evidence at all. If the owner
later provides a `ppma-gate`-class host on `ubuntu-24.04` or older, the labels move back and this
amendment retires.

## Amendment 18 (Proposed 2026-10-28, #1896): a nightly tag also publishes a prerelease

Status: **Proposed**; the owner accepts it. The rule is the owner's decision of 2026-10-28
(#1896): the release page should show the newest build, and the README's install path should
yield it. It **supersedes Amendment 14 point 3's last sentence** ("A nightly is a tag with no
GitHub Release") and the half of point 5 that reasoned from it; everything else in Amendments 14
and 15 stands.

**Why.** With tags only, the repository's release page showed `ppma-v0.1.0` — the biweekly stable
of 2026-10-23 — and nothing about the six nightly builds proved since, while
`PPMA_CHANNEL=nightly` could reach `ppma-v0.1.6` only as a bare tag. A reader on the release page
could not see, and could not install, the newest build; the README's *Install the PPMA app*
installed the stable release. The owner asked for the published version to follow the newest tag.

1. **The rule.** The `tag` job's script, `scripts/ci_nightly_tag.py`, publishes a GitHub Release
   for the tag it creates, in the same job and under the same permissions (`contents: write`): the
   release's `tag_name` and `name` are the tag, `target_commitish` the tagged commit, its body
   names the evidence (the jobs of the night, each with its result, and the run URL) and how to
   install it, `prerelease: true`, `make_latest: "false"`.

   | Event | Tag | Release |
   |---|---|---|
   | Biweekly stable (Amendment 4) | `ppma-vX.Y.0` | a Release, signed connectors, *Latest* |
   | Green full nightly (Amendment 14) | `ppma-vX.Y.(Z+1)` | a **prerelease**, no assets, never *Latest* |

2. **Nothing that names a stable version changes.** `prerelease: true` keeps GitHub's *Latest* on
   the newest stable `X.Y.0`, and the dashboard's `latest` (`dashboard/gsb/collectors.py`, the
   first non-draft, non-prerelease release) with it. `scripts/ci_connectors.py` still filters
   `X.Y.0` (`Assets.newest_tags`), so signed connectors stay attached to stable releases only;
   the nightly release carries no asset, and `ppma_bridge.connector_download` keeps answering
   "no release" for `Z > 0`. `scripts/ci_release.py`'s `publish` (the release PR's version) is
   untouched. *(The connectors half is superseded by Amendment 19, #1962: the index is attached
   to every release, the nightly's included, and only the `publish` half stands.)*
3. **The tag stays the source of truth.** `install.sh` and `install.ps1` keep resolving installs
   from the `ppma-v*` tags, so the release page and the nightly channel list the same versions,
   and a release deleted by hand changes no install. `PPMA_CHANNEL=nightly` still means the
   newest tag, stable or nightly.
4. **Idempotent, never destructive.** The release is created once: a 422 means one is already on
   the tag and is left alone (read back, reported). A tag that already exists on *another* commit
   publishes nothing — that release is another night's. A failed release call prints a warning and
   keeps the run's line and the tag: the job is `continue-on-error` and the tag is already made.
5. **The README installs the newest release.** *Install the PPMA app* documents
   `PPMA_CHANNEL=nightly` — the newest `ppma-vX.Y.Z` release — as its command, and `stable` as the
   biweekly channel and the one that downloads signed connectors. Rejected as the default: see
   below. *(Superseded by Amendment 19, #1962: the nightly is the default and every release
   downloads signed connectors.)*

**Rejected: make the nightly the `install.sh` default channel.** A fresh install would then start
on a build that was proved by one night's run rather than by the biweekly release's upgrade test
and signed artifacts, and nine installs in ten want the stable one; the README can name the nightly
without moving the default. *(Reverted by Amendment 19, #1962, on the owner's call: the newest
proved build is what a fresh install should be, and the signed artifacts no longer depend on the
channel.)*

**Rejected: one release per night, *Latest* kept on the newest build.** That is exactly what
`prerelease: true` gives on the release page (newest first, marked *Pre-release*) without making a
one-night build the version GitHub and the dashboard call current.

**Consequences.**
- The release page shows every nightly since this amendment as a prerelease, newest first, with
  the run that proved it; the first one can only be verified after the first green full nightly
  with this change on `main`.
- A re-run of the `tag` job alone re-reads the night's proof (Amendment 14 point 3) and finds the
  release already there, so a retried night never rewrites a release body.
- Deleting a nightly release leaves its tag: the nightly channel keeps offering that build, and a
  re-run of the night will not publish it again (Amendment 14: a commit already tagged is left
  alone). Re-publishing is a manual act, deliberately.

## Amendment 19 (Proposed 2026-10-29, #1962): the nightly is the default channel, and every release carries its own signed connectors

**Supersedes Amendment 14 points 4 and 5 and Amendment 18 point 5**, and answers Amendment 18's
"Rejected: make the nightly the `install.sh` default channel": the owner asked for the newest
proved build on a fresh install (#1962), and the cost that rejection named — losing the signed
connectors — is paid by attaching them to every release instead of by keeping the default stable.

1. **`PPMA_CHANNEL` unset is the nightly channel.** `scripts/install.sh` and `scripts/install.ps1`
   resolve the newest `ppma-vX.Y.Z` tag — a stable release when it is the newest — with no
   environment. `stable` still means the newest `X.Y.0`, `main` the rolling version, and
   `PPMA_REF` pins one ref; the tray keeps updating within the channel it recorded. A fresh
   install therefore starts on a build the full nightly (soak and live) proved, never on `main`.
2. **Every release carries the signed connectors.** `scripts/ci_connectors.py` no longer filters
   `X.Y.0` (`Assets.newest_tags` takes the newest `REPAIR` tags, stable or nightly) and signs each
   index for its own tag's version, so a nightly's `connectors.json` names that nightly. The
   assets go up with the same key, the index last, and a release that has one is left alone.
3. **An install is its tag, and the installer's record says which.** `release_of` in
   `ppma_bridge.connector_download` no longer requires a stable version: it reads
   `<tool env>/share/ppma/install.json` and accepts an install whose `ref` is `ppma-v<version>`
   and whose `version` has the release form `X.Y.Z`. The distribution's metadata cannot stand in:
   `install.sh` builds every tag's wheel from its tree, whose `pyproject.toml` still names the
   last stable release, so it reads `X.Y.0` for every nightly. A rolling `main` install, a branch
   pin and a development build (`X.Y.(Z+1).devN`, `…+dirty`) are not `X.Y.Z` and still offer
   their shipped wheels only. `installed_version` is that one answer, and
   `connector_install.Installer` without a `Downloads` (the `ppma-bridge connect` path) uses it
   too, so it no longer judges a nightly's downloaded connectors by the metadata's floor.
4. **Nothing verification-side changes.** The index must still verify against the Bridge's Ed25519
   key, name the install's tag, carry that version in `ppma`, and the wheel must match its signed
   sha256. A nightly release stays a *prerelease*, so GitHub's *Latest* and the dashboard's
   `latest` stay on the newest stable `X.Y.0` (Amendment 18).

**Accepted cost.** A nightly is proved by one night's full run, not by the biweekly release's
upgrade test, and a fresh install now starts there. The channel offers tags only, never `main`,
and re-running the installer upgrades within it, so a stable release is one
`PPMA_CHANNEL=stable` re-run away.

**Consequences.**
- `release-ppma.yml`'s connectors step now backfills the newest `REPAIR` releases, so after this
  lands it attaches an index to the nightlies already on the page (at most `REPAIR` of them).
- A nightly tagged after that step's run gets its index on the next run (the release job is daily,
  on a schedule and on dispatch). Until then its install reports `no_release` and offers the
  connector wheels it ships, which is the whole behaviour of a nightly install before this
  amendment.
- A nightly install downloads connectors built from its own tag's tree. A copy installed from
  another release stays inactive until that release offers one: `connector_install` compares the
  copy's recorded `ppma` with the install's version.

## Amendment 20 (Accepted 2026-10-29, owner, #2038): M4 mechanisms and M6 content establish cadence assurance

The owner approved the 2026-10-29 coverage audit and asked to update the existing catalogue and
cadence policy, then split delivery between M4 mechanism issues and M6 scenario-content issues.
This **supersedes Amendment 16 point 3's aggregate ≥1 weekly / ≥2/3 biweekly acceptance** and
**point 7's advisory per-task performance policy**. It **leaves Amendment 16 point 5 unchanged:
findings remain advisory**. It also supersedes the advisory-only GUI status recorded in
`docs/specs/regression-scenarios.md` §15 and D12 **for the required product journey**; Amendment
17 (the GUI lane's CN runner pool) is unchanged. Standard §3.0/§4.1 and regression-scenarios §17
specify the approved target. Existing deployed gates change only through their linked
implementation PRs; this amendment itself enables none.

1. **Required capability proof.** Each critical capability has a daily automated anchor in an
   independently reviewed coverage manifest. Every required behaviour and deterministic edge
   passes; lifecycle exclusion, omitted rows, missing evidence and an unrelated passing case
   cannot satisfy it. A 2/3 majority applies only within equivalent stochastic repetitions or
   variants of one behaviour. Hard failures always win. Existing `make check`, soak, live,
   Missions and provenance checks remain required. The GUI product journey joins the required
   nightly evidence once implemented, rather than remaining permanently outside tag needs.
2. **Weekly means recoverable.** Known required edge/recovery cases pass. Install previous
   stable with populated state/credentials/work/liabilities, upgrade to the exact candidate,
   exercise it, then restore the matching checkpoint backup into the rollback binary and do
   useful work. Pin binaries, backups, schema, recovery point and tested rows. Never downgrade
   an incompatible database in place. Historical tags remain immutable evidence of their own
   checks; a tag or old-stable install alone does not prove this stronger recovery claim.
3. **Best verified, never rolling deterioration.** Calibrated required task metrics decide
   nightly, checkpoint and release assurance: positive lower-is-better metrics may be at most
   5% above their best verified reference; accuracy may be at most 5% below its best with fixed
   absolute floors. Use standard §4.1's five-cohort bootstrap, independent confirmation and
   conservative pair reducer. Later improvements also need independent confirmation; accepted
   worse samples never relax the reference. Recent-five medians diagnose trends only. Retain
   append-only authenticated history, all retry/failed-call costs and explicit unknown usage.
   Changed workload/model/environment keys require separate strata and paired bridge evidence
   that preserves the inherited performance envelope across successive bridges. A bridge that
   only preserves quality cannot authorize a cost increase from 100 to a new 200 reference.
   An incomparable or regressing bridge requires explicit owner approval of the quantified
   regression and replacement bound/scope; a reset never silently clears performance debt.
   Pin noise calibration/absolute zero or signed-growth bounds. Missing required measurements
   or history give incomplete assurance. Keep the existing #1557 soak guard while supplementing
   its recent-night physical-ask evidence with per-task global-best comparisons.
4. **Nested scope and budgets.** Nightly proves daily usefulness on its pinned row; weekly adds
   known edge/recovery confidence; biweekly adds duration, required platform/backend rows and
   current manual sign-offs on the frozen SHA. The nightly performance pack is exactly the
   reviewed coverage manifest's `short-task-performance-pack` case binding, not any case that
   happens to report a metric. A bound case is valid only when it is nightly, applies to the
   pinned main row, declares `repeats: 3`, declares at least one performance metric it feeds, and
   is not retired. An absent or empty binding, or any invalid bound case, yields no pack: every
   nightly case runs one repeat and required performance evidence stays NO_BASELINE/BLOCKED.
   Ordinary nightly cases run one repeat; valid pack cases run three. Reservation is
   `(effective r + 1) × budget` per nightly case, where `r` is 3 only for a valid pack case and 1
   otherwise: 2x an ordinary case and 4x a valid three-repeat pack, because the single soft retry
   is per case, recorded on the failing repeat, not per repeat. Every repeat and that retry reserve
   plus all remaining nightly cases fit the same hard 300-call/45-minute combined cap. The soft
   retry may decide a pack repeat's functional verdict, but a retried case or repeat cannot seed a
   qualified cohort. An unaffordable pack is reduced or moved to the weekly; never raise a cap or
   drop a required anchor. Repeat-aware admission is future M4 work (#2039/#2054); the current
   validator does not enforce it. Weekly keeps three repeats and its 1,500-call cap.
   Reuse fake/in-suite proof instead of silently dropping coverage or raising caps.
5. **Honest rollout.** Report functionality, coverage, recovery and performance separately.
   Bootstrap exceptions cannot be called full cadence PASS. D9's report-only window remains as
   recorded, but full required safety proof is prerequisite to the stronger claim. D10 remains
   Windows-required/macOS-optional, so the required matrix grants no Mac/EventKit assurance.
   Multi-day manual proof needs the same SHA frozen for the actual elapsed duration; compressed
   walkthroughs are labelled accordingly. Freeze/sign-off, versioning and merge-gate rules stand.

Implementation: M4 mechanisms are #2039 (coverage admission/aggregation), #2040 (executable
steps/evidence), #2052 (trusted measurements/history), #2053 (best-reference comparison) and
#2054 (promotion-gate wiring). M6 scenario content is #2041–#2046 (nightly anchors), #2047–#2051
(weekly edges and recovery), #2055 (biweekly depth) and #2061 (benchmark workloads/cases split
from #2054). The catalogue §8 records dependencies and exact file/test targets through the
linked issues. M4 owns implementation/verification of the mechanisms; M6 owns the concrete
scenario pool and its coverage/cadence campaigns. A complete mechanism must refuse absent M6
evidence. M4 can complete on its verified mechanisms without claiming that M6 content exists;
full cadence assurance needs both. No Core boundary, north contract, app authority or PR
live-call rule is changed.

## Amendment 21 (Accepted 2026-10-30, owner, #2150): an answer round wakes the gate once

**Why.** Amendment 9 made a PR conversation comment the immediate route for any finding, so every
`F<n>: …` reply woke `Gate queue`: `auto` re-judged the PR and `merge` walked every open PR.
Agents answer a review in one round — a line per finding, inline replies, resolved threads — and
the round often spans several comments. On 2026-10-30 PR #2108 posted two answers 8 s apart and
started two runs, the second cancelling the first; a resolve-only round started no run at all and
waited for the sweep or a manual dispatch. The per-comment wake bought seconds and cost a runner
job and a merger pass per reply.

1. **Only the round's summary comment wakes the route.** A PR conversation comment wakes `auto`
   and `merge` only when it is posted and carries `<!-- ppma-gate:evaluate -->`; Gate queue's
   `issue_comment` trigger is `types: [created]`, so editing or deleting a comment starts no run
   at all. Plain answers, edits, deletions and thread resolutions are evidence and wake nothing.
2. **Answers are unchanged.** What counts as an answer, who may give it, and the provenance and
   freshness rules of Amendment 7 point 3 stay as they are. The marker is a trigger, not a
   credential: a marker posted while findings remain unanswered still leaves the gate pending
   (fail closed), and a bot's comment is still excluded.
3. **The round closes once.** The author posts one summary comment carrying the marker after the
   answers and resolutions; it may also hold every `F<n>: <fix or reason>` answer, as `FINDING_REPLY`
   accepts one at the start of a markdown list item (`- F1: fixed`) or in bold. That comment is
   exactly one `auto` and one `merge`, so an answer round costs one evaluation instead of one per
   reply.
4. **The sweep stays the fallback.** Answers, inline replies and resolutions without the marker
   are read by the 15-minute sweep (Amendment 8) exactly as before, and the manual dispatch
   (`gh workflow run gate-queue.yml -f pr=<n>`) still re-evaluates any PR at once. Nothing waits
   on a marker for correctness; only latency does.
5. **The pending status names the marker.** `review_finding_problems` puts the route inside the
   140-character status description, eliding finding IDs before it never elides the instruction.

**Verification.** `tests/ci/test_workflow_gate_split.py` asserts the marker on both jobs and its
negative cases (a plain answer, a bot's comment, a merger notice);
`tests/ci/test_ci_gate_auto.py` covers the status wording and its length. The acceptance test is
one live round: several answers and a thread resolution start no run, and the summary comment
starts exactly one `auto` and one `merge`.
