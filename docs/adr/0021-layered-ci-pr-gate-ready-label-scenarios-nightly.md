# ADR-0021: Layered CI — PR gate, `ready` label, scenario gate, nightly

- Status: Accepted (2026-10-16, owner), as amended below (#117, #318)
- Date: 2026-10-13
- Amends: ADR-0010 ("CI runs `make check` and nothing else")
- Amended 2026-10-16 (#318, owner): tier 3 (the scenario gate) and the nightly's takes are
  removed with the fixture backend (#278). See "Amendment" at the end.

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

## Amendment (2026-10-16, #324): a replayed nightly

Record/replay is honest on the real backend (#324): a live answer reads `record:<agent>`, a
cassette answer `replay:<agent>`, a record take starts a fresh cassette, and the take reports its
live calls against its hits. Tier 5 gains a job that checks flows, not just units:

- **What is replayed.** The flows of the live system tests (`tests/live/test_live.py`: a meal over
  target becomes an entry and a decision; a user request is answered), played by one driver
  (`tests/replay/flows.py`) on the demo profile with fixed inputs: the demo clock, sequential ids,
  app messages with fixed ids and times. A replay matches each model question byte for byte and a
  recorded answer names entry ids, so only a take with fixed inputs is replayable. The health
  suite is not the source until it follows `main` (#137).
- **Tier 5** is tier 1 plus `replay` (`make replay-system`): the flows replayed from
  `ci/cassettes/system.json` with zero model calls (decision 7 and AGENTS.md §4 inv. 12 hold).
  It fails on a replay miss, on any live call, or on a flow check. Tier 1 runs the same driver on
  the fake agent, record then replay, so a change that makes the flows unreplayable fails its PR.
- **Re-record policy.** Matching is exact (`ask_request_key`): a change to a prompt, a context
  rendering, an answer schema or a flow makes the recording miss from that question on. The PR
  that makes such a change re-records in the same PR (`make record-system`: a maintainer with the
  `claude` CLI; it replays the fresh recording before replacing the old one and prints the cost,
  which goes in the PR body), as the golden was re-blessed before. A night that fails only on
  misses means the recording is stale: re-record it, never skip or delete the job.
- **Proposed, not decided:** a semantic fallback key (the Core names a question's subject on
  `AskRequest`; the replay answers a changed question from its subject as a counted *stale hit*,
  nightly only, never in a demo). It changes the `ask` port, so it waits for the owner's answer
  on #324 and would amend this section.
