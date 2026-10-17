# ADR-0021: Layered CI — PR gate, `ready` label, scenario gate, nightly

- Status: Accepted (2026-10-16, owner), as amended below (#117, #318, #330)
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
  token on this repository with read and write on contents, pull requests, issues, actions and
  workflows, and read on commit statuses); without it the merger merges with the workflow token and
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

## Amendment 4 (Proposed 2026-10-17, #523)

Status: **Proposed**. Amends decision 4 (a green gate on a head behind `main` is stale) and
Amendment 3 point 2 (the merger updates the oldest behind PR).

**Why.** The merger merges only a head that contains the current `main`. After each merge every
other green PR is behind, so it is updated and judged again, one at a time: N green PRs cost about
N²/2 tier-1 runs on the hp-laptop runners, every PR branch is rewritten N times, and updating needs
the owner's `PPMA_MERGE_TOKEN` (a push with the workflow token starts no workflows). The rule
exists for one reason: two PRs that each pass can break `main` together. That reason needs the
*combination* tested, not every PR branch rewritten.

1. **`merge-gate` judges the PR's change.** It stays on the PR's head and says that this change
   passed tier 1 and review. `main` moving no longer makes it stale, and the merger never updates
   a PR branch.
2. **What lands is tested as it lands.** The merger builds the branch `merge-queue/staging`:
   the current `main`, then each eligible PR with a green `merge-gate` merged in (oldest first, at
   most 6), through GitHub's merges API. It dispatches `ci.yml` on that branch (`check` on the
   `ppma-ci` pool, the pool for PR code; a dispatch with the workflow token does start a run).
   The merge commits name their PR and head, so the batch can be read back from the branch.
3. **Green lands by fast-forward.** When `check` passes on the staging head and that head still
   sits on the current `main` with every PR of the batch unchanged and eligible, `main` is moved
   to that exact commit (no new merge commit). GitHub marks each PR merged because its head is now
   in `main`. `main` only ever holds commits that tier 1 passed.
4. **Red bisects.** A failed batch of more than one PR is rebuilt with its first half. A PR that
   fails alone gets the commit status `merge-queue` = failure on its head and leaves the queue
   until it is pushed again. A PR that conflicts with another PR of the batch is left out of that
   batch; one that conflicts with `main` is told so, as before.
5. **Stale batches are rebuilt.** If `main` moved (a person merged), a PR of the batch was
   pushed, or it stopped being eligible, the next run rebuilds the branch; the running check is
   cancelled by `ci.yml`'s concurrency group.

**Consequences.**
- One `check` run tests up to six PRs. A failure costs about log₂ of the batch size in extra runs.
- `PPMA_MERGE_TOKEN` is needed only for PRs that change `.github/workflows/`: GitHub refuses a
  commit that changes workflows from the workflow token, so without the merge token those PRs stay
  out of batches and a person merges them. Everything else (staging branch, dispatch,
  fast-forward, statuses) works with the workflow token. A fast-forward with that token starts no
  push workflow on `main`, so CI does not re-run the tested commit and the merger dispatches the
  contracts release itself, as before.
- The dispatched run uses the staging branch's own `ci.yml`, as a `pull_request` run uses the PR's.
  PRs that change workflows still need a person's `ready` before they enter a batch.
- `main`'s history keeps a merge commit per PR (made by the merges API with the PR's title), as
  the merge button did.
- Decision 4's rule for the future ruleset changes: require `merge-gate` on the PR, not an
  up-to-date branch (the merger guarantees that the combination was tested).
