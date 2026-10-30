# Labeling Standard

Labels drive automation in this repo. Every agent and every human follows this standard. Do not
invent labels outside the axes below; repo-specific values are allowed only for `area/*` and
`gate/*`.

## Conventions

- Format: `axis/value`, lowercase kebab-case.
- One color per axis (see the manifest).
- Cardinality is enforced by the label-lint workflow (`.github/workflows/label-lint.yml`):
  - one or more: `type/*`, `source/*`
  - exactly one: `priority/*`
  - zero or one: `size/*`, `agent/*`
  - zero or more: `area/*`, `status/*`, `gate/*`
- Minimum on every issue: `type/*` + `source/*` + `priority/*`. An issue missing any of them gets
  `status/triage` automatically and must not be worked on.

## Issue labels

### `type/*` — what the issue is about (one or more)

An issue may carry several types when its requirements are mixed (common for human-filed issues,
e.g. `type/feature` + `type/docs`).

| Label | Meaning |
|---|---|
| `type/bug` | Wrong behavior vs. intended or documented behavior |
| `type/perf` | Same behavior, faster or cheaper (latency, memory, throughput, cost) |
| `type/feature` | New capability that does not exist yet |
| `type/enhancement` | Improvement to an existing capability, not performance-related |
| `type/refactor` | Internal restructuring with no behavior change |
| `type/test` | Test coverage, flaky tests, test infrastructure |
| `type/ci` | Build, CI, gates, tooling, dev environment |
| `type/docs` | Documentation only |
| `type/security` | Vulnerability or hardening |
| `type/chore` | Dependency bumps, housekeeping |

### `source/*` — where the issue was found (one or more)

An issue found independently on several occasions carries every source. Each extra source is
evidence the issue matters, and a reason to re-check its priority.

| Label | Meaning |
|---|---|
| `source/incidental` | Discovered while working on something unrelated |
| `source/planned` | Roadmap or deliberately scoped work |
| `source/review` | Raised in a PR review, out of that PR's scope |
| `source/ci` | Surfaced by a CI failure on the default branch |
| `source/user` | Reported by a human user or maintainer |
| `source/nightly` | Found by the nightly run |
| `source/weekly` | Found by the weekly run |
| `source/biweekly` | Found by the bi-weekly run |
| `source/routine` | Found by other scheduled audits (deps, security sweeps) |

### `priority/*` — urgency (exactly one)

| Label | Meaning | Handling |
|---|---|---|
| `priority/critical` | Default branch broken, data loss, security hole, blocked work | Drop everything; notify a human |
| `priority/high` | Significant impact | Next in line |
| `priority/medium` | Normal backlog | Default when unsure |
| `priority/low` | Nice to have | Only when nothing higher is open |

### `blocker` — release gating (flag, combinable with any priority)

Must be closed before the next release or milestone. Orthogonal to priority: priority is *when*,
blocker is *whether we can ship without it*.

### Optional axes

| Label | Meaning |
|---|---|
| `area/<component>` | Component or subsystem; values are repo-specific |
| `size/s` | Roughly under an hour |
| `size/m` | Roughly half a day |
| `size/l` | Needs a design or plan before implementation |
| `agent/ok` | Maintainer opt-in to unattended work; eligibility checker must also approve |
| `agent/human-only` | Needs a human decision; agents must not implement it |

## Unattended AI issue pickup (Issue #689)

**Classification is not authorization.** A classifier may suggest existing type/source/priority/area/size
labels, but only a maintainer grants or revokes `agent/ok`; `agent/human-only` is an overriding veto.
The one automation that sets `agent/human-only` is the human-filed issue triage below (#1260),
which pairs it with `status/review-needed` on every issue a person opens.
Reusing the current taxonomy: a "debug" issue is `type/bug`, "performance" is `type/perf`;
"core" is `area/core`, not `type/core`. `type/ci` and `type/test` are currently **human-only by
default** for autonomous pickup; they can be considered for a later, separately reviewed policy.

The read-only predicate in `scripts/ci_issue_autonomy.py` admits an issue only when all apply:

- The issue is **open, unassigned, not claimed/blocked/needs-info/triage**, is not a release
  `blocker`, has `agent/ok` and does not have `agent/human-only`.
- Types are **only** `type/bug` and/or `type/perf`. A mixed `type/feature`, `type/enhancement`,
  `type/refactor`, `type/security`, `type/ci`, etc. is denied, even if also a bug.
- Exactly one `priority/*` among high/medium/low, one `size/s` or `size/m`, at least one
  `source/*`, and exactly one **non-sensitive** `area/*`. Large/critical/ambiguous issues fail
  closed. `area/core`, `area/contracts`, `area/bridge`, `area/storage` always need human review.
- The description has nonempty `## Scope`, `## Acceptance criteria`, and `## Test plan`
  sections; bugs additionally have `## Reproduction` and `## Expected behavior`, while
  performance changes have a quantitative `## Baseline` and `## Target` (with units).

Human approval alone is insufficient if the scope later expands. **No model content, issue comment,
or prompt can set `agent/ok`**, override the predicate or authorize a code change. Each AI runner
must fetch fresh labels/state immediately before claiming, confirm there is no linked or active PR,
and use a single bounded work item. A claim should be collision-safe (refetch after setting
`status/claimed` and verify unique ownership). Inspect the proposed diff: crossing the declared
area, changing contracts/bridge/core/security or requiring product choices stops autonomy and
escalates to a human. The runner must add regression tests and evidence, link the issue in its PR,
and stop on failed CI, unclear tests, review comments, max attempts, or `pr/hold`. The existing
CI/check/hygiene/review/merge-gate is never bypassed. Separate bot identity and review timing are
tracked in #126 and #670.

**Current deployment is a queue report, not an autonomous coding bot.** The GitHub-hosted,
read-only `.github/workflows/ai-issue-queue.yml` runs at 00:00 UTC (08:00 Asia/Shanghai; scheduled
jobs may be delayed) and can be manually dispatched. It shows up to ten eligible issues in the
workflow summary. It cannot claim, change labels, push, open PRs or merge. An approved coding
executor must separately implement and enforce the lifecycle above before unattended coding is
enabled. To dry-run a local issue fixture:

```sh
python3 scripts/ci_issue_autonomy.py --repo OWNER/REPO --issue-file issue.json --format json
```

### `status/*` — issue lifecycle

| Label | Set by | Meaning |
|---|---|---|
| `status/triage` | Automation | A required axis is missing |
| `status/claimed` | The agent starting work | Prevents two agents taking the same issue |
| `status/blocked` | Agent or human | Waiting on another issue/PR (link it in a comment) |
| `status/needs-info` | Agent or human | Cannot proceed without clarification |
| `status/review-needed` | Automation | A human-filed issue awaits a maintainer's review; always set with `agent/human-only` |

Duplicate / won't-fix use GitHub close reasons, not labels.

**Human-filed issues (#1260).** `.github/workflows/issue-triage.yml` runs on `issues: opened`: an
issue whose author is not a bot always carries **both** `agent/human-only` ("no bot") and
`status/review-needed` — one call applies the pair, and the run repairs an issue that carries only
one of them — is assigned the owner `.github/CODEOWNERS` names for a catch-all rule when nobody is
assigned yet, and gets one marker comment that @-mentions that owner. Re-running is idempotent
(same labels, same assignee, the comment edited in place), so a maintainer who deliberately
removes one label is not overridden; dispatching the workflow again is what repairs it. A
bot-authored issue (dependency bump, nightly/CI failure, review follow-up) is left alone, and so
is an issue that already carries `agent/ok`: that is a maintainer's grant, which this automation
neither contradicts with the veto beside it nor revokes. This is the one place automation sets
`agent/human-only`; agents still never do so themselves.

## PR labels

PRs must link an issue (`Closes #N`). PRs inherit type and priority from the issue; their own
labels describe state.

| Label | Set by | Meaning |
|---|---|---|
| `pr/ready` | Automation | All required checks green, mergeable, issue linked |
| `gate/<gate-name>-failed` | Automation | That gate is failing; removed when it passes again. One label per gate failure pattern |
| `pr/needs-human` | Automation / auto-fix | Auto-fix gave up (N attempts or unresolvable conflict); the agent loop stops |
| `pr/hold` | Humans only | Auto-merge must not merge, even if green |
| `pr/hold-override` | Owner only | Releases one feature merge while the nightly red-streak throttle holds (#2067); the merger removes it once merged |
| `pr/still-relevant` | Maintainers only | Optional override: re-attests this PR against current main and linked Issue changes; expires after twenty more merges or another linked Issue update. Never required: the OpenCode relevance re-check attests automatically (#1027) |
| `pr/no-issue` | Automation | No linked issue; blocks merge |
| `type/*` (mirrored) | Automation | All `type/*` labels copied from the linked issue(s), for changelogs |

## Rules for agents

1. When filing an issue, always set `type/*`, `source/*`, `priority/*`. Set every `type/*` that applies; do not drop one to fit a single label. If unsure of priority, use `priority/medium` and say so in the body. Add `area/*` and `size/*` when you can tell.
2. Issues you discover while working on something else are `source/incidental`; file them, do not fold them into the current PR. Search open issues first: if the issue already exists, do not file a duplicate. Add your `source/*` label (if new) and the matching `type/*` (if new), and comment with where you hit it and why it matters to that work. If that raises the impact, propose a priority change in the comment; raise it yourself only up to `priority/high`.
3. For unattended pickup, require the current issue to pass `scripts/ci_issue_autonomy.py` (LABELING.md, #689), not merely `agent/ok`. Only small/medium `type/bug` or `type/perf` issues with evidence, a maintainer opt-in, and a safe area qualify. Never auto-pick up `blocker`, `priority/critical`, features, or sensitive core/contract/bridge/storage work. Recheck immediately before claiming. Supervised human delegation is a separate path.
4. Before you start work on an issue, refetch it: if it is assigned to someone else, do not start; comment and leave it to them. Otherwise assign it to the developer you work for (the person whose account or session you act for) and add `status/claimed`, then refetch and confirm you are the only assignee. Remove both if you abandon the work. This keeps two developers from building the same issue and clashing at PRs (#712).
5. Never add or remove `pr/hold`, `agent/human-only`, or `blocker` on your own judgment (the issue-triage workflow of #1260 does, as automation following this standard). File `priority/critical` only with concrete evidence and flag a human.
6. Never set `pr/*` or `gate/*` labels by hand; they belong to automation.
7. Do not create labels outside this standard. If a new `area/*` or `gate/*` value is needed, add it to the manifest below in the same PR.

**Old-PR relevance gate (#924, automated by #1027).** Twenty PRs merged into main since a PR was
opened (or since its last relevance attestation), or a subsequent status/metadata event on any
same-repo linked Issue, makes the PR need a new relevance attestation. The gate gets one
automatically: the sweep posts an `opencode-relevance:request` comment and re-runs main's OpenCode
review of the head, which judges the PR against the PRs merged since and the linked Issues'
current text. A review of the current head that says **still relevant** is the attestation; one
that says **may be stale** fails `merge-gate` with its reason and a PR comment (deemed not
related: update and push, or close the PR). At most three re-checks per head; no verdict after
them fails the gate too. A maintainer
`pr/still-relevant` label is an optional override, meaningful only when its GitHub `labeled` event
was authored by an `admin`/`maintain` collaborator after the changes under review (remove and
re-add to renew). This is in addition to, never instead of, CI/check, hygiene, OpenCode review,
`merge-gate`, and `pr/hold`. Agents never add the label themselves. The gate recomputes relevance
immediately before the merge write, so another PR merged during a queued job cannot sneak stale
code into main. Changes to linked Issue labels, state, metadata, or milestone count even when the
Issue remains open; comments alone do not change Issue status.


## Repo-specific values

`area/*` follows the component split of `ARCHITECTURE.md` §2 and the repo layout:

| Label | Covers |
|---|---|
| `area/api` | `src/ppma/api` (HTTP/SSE binding, GUI assets served at `/app/`) |
| `area/runtime` | `src/ppma/runtime` (lanes, timers, delivery, dispatches, observation) |
| `area/core` | `src/ppma/core` (Epistemic Core: Ingestor, Commander, surface, skeleton) |
| `area/missions` | `src/ppma/missions` (sandboxed dispatches) |
| `area/storage` | `src/ppma/storage` (ports, SQLite, backup) |
| `area/hyper-agent` | `src/ppma/hyper_agent` (`ask`, engines, call policy, trust) |
| `area/bridge` | `bridge/` (ppma-bridge, App SDK) |
| `area/connectors` | `connectors/*` (eventkit, gcal, gmail, code) |
| `area/contracts` | `contracts/`, `conformance/`, `docs/contract.md` |
| `area/desktop` | `desktop/`, `scripts/install.*`, the app shell |

`gate/*` has one label per distinct way a required check fails. `check` and `hygiene` are single
jobs (they are the required checks), so the failing *step* names the gate:

| Label | Fails when |
|---|---|
| `gate/lint-failed` | `check`: `make lint` (ruff, docstrings, suppression audit) |
| `gate/types-failed` | `check`: `make types` (mypy --strict) |
| `gate/arch-failed` | `check`: `make arch` (import-linter) |
| `gate/test-failed` | `check`: `make test` |
| `gate/conformance-failed` | `check`: `make conformance-fake` / `conformance-default` |
| `gate/contracts-failed` | `check`: contract drift or breaking-change step |
| `gate/hygiene-failed` | `hygiene`: issue link, title, generated-files or CI-path rules |
| `gate/secrets-failed` | `hygiene`: gitleaks finds a secret |
| `gate/review-failed` | OpenCode Review workflow fails |

A failing `check`/`hygiene` job whose failed step is none of the above is labeled by the job:
`gate/check-failed`, `gate/hygiene-failed`.

## Manifest

Source of truth for label names, colors and descriptions. `scripts/sync-labels.sh` reads this
table (`gh label create --force`).

| Label | Color | Description |
|---|---|---|
| type/bug | 1D76DB | Wrong behavior vs. intended behavior |
| type/perf | 1D76DB | Faster or cheaper, same behavior |
| type/feature | 1D76DB | New capability |
| type/enhancement | 1D76DB | Improvement to existing capability |
| type/refactor | 1D76DB | Restructuring, no behavior change |
| type/test | 1D76DB | Tests and test infrastructure |
| type/ci | 1D76DB | Build, CI, gates, tooling |
| type/docs | 1D76DB | Documentation only |
| type/security | 1D76DB | Vulnerability or hardening |
| type/chore | 1D76DB | Dependencies, housekeeping |
| source/incidental | 5319E7 | Found while working on something unrelated |
| source/planned | 5319E7 | Roadmap or scoped work |
| source/review | 5319E7 | Raised in PR review, out of scope there |
| source/ci | 5319E7 | CI failure on the default branch |
| source/user | 5319E7 | Reported by a human |
| source/nightly | 5319E7 | Found by the nightly run |
| nightly/red | B60205 | The open nightly red-streak state issue the merger throttles on (#2067) |
| source/weekly | 5319E7 | Found by the weekly run |
| source/biweekly | 5319E7 | Found by the bi-weekly run |
| source/routine | 5319E7 | Found by other scheduled audits |
| priority/critical | B60205 | Drop everything; notify a human |
| priority/high | D93F0B | Next in line |
| priority/medium | FBCA04 | Normal backlog |
| priority/low | 0E8A16 | Nice to have |
| blocker | 000000 | Must close before next release/milestone |
| size/s | BFD4F2 | Under ~1 hour |
| size/m | BFD4F2 | ~Half a day |
| size/l | BFD4F2 | Needs a design first |
| agent/ok | 0E8A16 | Agents may implement unattended |
| agent/human-only | D876E3 | Needs a human decision |
| status/triage | EDEDED | Missing a required label |
| status/claimed | EDEDED | Someone is working on it |
| status/blocked | EDEDED | Waiting on another issue/PR |
| status/needs-info | EDEDED | Needs clarification |
| status/review-needed | EDEDED | Human-filed issue awaiting a maintainer's review |
| pr/ready | 0E8A16 | Checks green, mergeable, issue linked |
| pr/needs-human | D93F0B | Auto-fix gave up |
| pr/hold | B60205 | Do not merge |
| pr/hold-override | D93F0B | Owner releases one feature merge while the nightly red-streak throttle holds (#2067) |
| pr/still-relevant | 5319E7 | Maintainer reviewed stale PR applicability; expires on new merges or linked Issue changes |
| pr/no-issue | FBCA04 | No linked issue |
| area/api | C5DEF5 | API binding and served GUI |
| area/runtime | C5DEF5 | Runtime: lanes, timers, delivery |
| area/core | C5DEF5 | Epistemic Core |
| area/missions | C5DEF5 | Missions and dispatch sandbox |
| area/storage | C5DEF5 | Storage ports and adapters, backup |
| area/hyper-agent | C5DEF5 | HyperAgent: ask, engines, trust |
| area/bridge | C5DEF5 | ppma-bridge and App SDK |
| area/connectors | C5DEF5 | App connectors |
| area/contracts | C5DEF5 | North contract and conformance |
| area/desktop | C5DEF5 | Desktop shell and installers |
| gate/lint-failed | E99695 | Lint gate failing |
| gate/types-failed | E99695 | Type-check gate failing |
| gate/arch-failed | E99695 | Import-boundary gate failing |
| gate/test-failed | E99695 | Test gate failing |
| gate/conformance-failed | E99695 | Conformance gate failing |
| gate/contracts-failed | E99695 | Contract drift/breaking gate failing |
| gate/hygiene-failed | E99695 | PR hygiene gate failing |
| gate/secrets-failed | E99695 | Secrets scan failing |
| gate/review-failed | E99695 | OpenCode review failing |
| gate/check-failed | E99695 | Tier-1 check failing at an unclassified step |
