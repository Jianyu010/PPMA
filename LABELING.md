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
| `agent/ok` | An agent may pick this up and implement it unattended |
| `agent/human-only` | Needs a human decision; agents must not implement it |

### `status/*` — issue lifecycle

| Label | Set by | Meaning |
|---|---|---|
| `status/triage` | Automation | A required axis is missing |
| `status/claimed` | The agent starting work | Prevents two agents taking the same issue |
| `status/blocked` | Agent or human | Waiting on another issue/PR (link it in a comment) |
| `status/needs-info` | Agent or human | Cannot proceed without clarification |

Duplicate / won't-fix use GitHub close reasons, not labels.

## PR labels

PRs must link an issue (`Closes #N`). PRs inherit type and priority from the issue; their own
labels describe state.

| Label | Set by | Meaning |
|---|---|---|
| `pr/ready` | Automation | All required checks green, mergeable, issue linked |
| `gate/<gate-name>-failed` | Automation | That gate is failing; removed when it passes again. One label per gate failure pattern |
| `pr/needs-human` | Automation / auto-fix | Auto-fix gave up (N attempts or unresolvable conflict); the agent loop stops |
| `pr/hold` | Humans only | Auto-merge must not merge, even if green |
| `pr/no-issue` | Automation | No linked issue; blocks merge |
| `type/*` (mirrored) | Automation | All `type/*` labels copied from the linked issue(s), for changelogs |

## Rules for agents

1. When filing an issue, always set `type/*`, `source/*`, `priority/*`. Set every `type/*` that applies; do not drop one to fit a single label. If unsure of priority, use `priority/medium` and say so in the body. Add `area/*` and `size/*` when you can tell.
2. Issues you discover while working on something else are `source/incidental`; file them, do not fold them into the current PR. Search open issues first: if the issue already exists, do not file a duplicate. Add your `source/*` label (if new) and the matching `type/*` (if new), and comment with where you hit it and why it matters to that work. If that raises the impact, propose a priority change in the comment; raise it yourself only up to `priority/high`.
3. Pick up only issues with `agent/ok` and without `status/claimed`, `status/blocked`, `status/needs-info`, or `status/triage`. Order: `blocker` first, then priority (critical → low), then smaller `size/*` first.
4. Add `status/claimed` when you start; remove it if you abandon the work.
5. Never add or remove `pr/hold`, `agent/human-only`, or `blocker` on your own judgment. File `priority/critical` only with concrete evidence and flag a human.
6. Never set `pr/*` or `gate/*` labels by hand; they belong to automation.
7. Do not create labels outside this standard. If a new `area/*` or `gate/*` value is needed, add it to the manifest below in the same PR.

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
| `area/connectors` | `connectors/*` (eventkit, gcal, gmail, code; notify was removed, #629) |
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
| pr/ready | 0E8A16 | Checks green, mergeable, issue linked |
| pr/needs-human | D93F0B | Auto-fix gave up |
| pr/hold | B60205 | Do not merge |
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
