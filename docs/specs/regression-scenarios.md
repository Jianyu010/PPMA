# Regression scenarios: nightly, weekly and biweekly quality runs

- Date: 2026-10-23
- Status: **Accepted policy, being built.** The owner decided the policy points in §13 on
  2026-10-26 (#1283, #1476); §13.1 is the promotion matrix and ADR-0021 Amendment 16 records the
  decisions; Amendment 20 and §17 record the owner-approved 2026-10-29 strengthening (#2038).
  Each gate still switches on only after its evidence path has run green (standard
  §12.1; PPMA's current delivery order is §17.4).
- Catalogue: [`docs/plans/2026-10-26-scenario-catalogue.md`](../plans/2026-10-26-scenario-catalogue.md)
  lists the scenarios and cases PPMA should have and where each runs; the tree under
  `tests/scenarios/` stays the source of truth for what exists.
- Issues: #1283 (policy), #1285 (this reservoir and its PR gate), #1286 (case voting and judge),
  #1287 (baselines), #1284 (cadence orchestration), #1288 (platform matrix and human sign-off),
  #988 (E2E evidence runner), #1291 (manual long-trace cases), #1292 (feature-PR gate), #1293
  (GUI automation).
- Standard: [`docs/standards/release-and-regression-testing.md`](../standards/release-and-regression-testing.md)
  holds the product-neutral rules. This spec is PPMA's application of those rules, with
  product-specific field names, backend labels, and runtime routes.
- Source: the 2026-10-23 proposal *Release cadence and regression testing for PPMA and Tweakie*,
  and the owner's design review the same day.

## 1. Goal

Three cadences decide what a build on `main` is worth:

| Cadence | Runs | Humans | Green means |
|---|---|---|---|
| nightly | every required daily capability and nightly case (§17) | none | useful on the pinned row, with required calibrated performance bounds |
| weekly | nightly plus known required weekly edges/recovery (§17) | none | a usable rollback point on the tested rows, within calibrated bounds |
| biweekly | all required automated and manual proof on required supported rows (§17) | testers | exact candidate can release as `X.(Y+1).0`; optional rows remain outside assurance |

The initial PPMA **nightly and weekly execution row is Linux + `openai-compat`**, using
PPMA's pinned agent/model on the model-gateway runner. The biweekly uses every supported
platform/backend row (§15). Floor coverage must be attainable on the platform/backend row of
its cadence, not merely on a platform or backend the cadence never runs.

What a run executes is not code someone has to wire in. It is the tree under `tests/scenarios/`:
a developer adds a directory in their PR, and the next run picks it up. One runner executes every
tier; the three workflows differ only in schedule and `--tier`.

Non-goals: PR CI behaviour (it stays `make check` + `hygiene`, with no model calls, invariant
12); the release machinery itself (#527, #1284); cross-platform execution machines (#988, #1288).

## 2. Terms

| Term | Meaning |
|---|---|
| scenario | one feature's goal, e.g. "PPMA acts, asks or stays silent according to confidence". A directory under `tests/scenarios/` |
| case | one way the feature is used or can fail: a different wording, starting state or route to the scenario's goal. A directory under the scenario's `cases/` |
| repeat | running the *same* case again. Repeats feed the token and latency medians, never the vote |
| tier | the cheapest cadence that runs a case: `nightly`, `weekly`, `biweekly` or `manual` |
| hard invariant | a property checked on every case run that no vote can override |
| predicate | a check of the case's goal, read from PPMA's state (ledger, feed, apps), not from prose |
| verdict | `PASS`, `FAIL`, `BLOCKED` (an **applicable** case cannot finish because its runner, backend or judge is unavailable), `NOT_RUN` (e.g. cap), `STALE` (sign-off for another SHA, case hash, platform, backend, agent or model). Platform/backend mismatch is **not applicable**, not BLOCKED (§7.1). |

## 3. Layout

```
tests/scenarios/
  README.md                         how to add, change, retire a case (§11)
  __init__.py  __main__.py          the runner: python -m tests.scenarios
  schema.py  select.py  run.py  steps.py  predicates.py  invariants.py  judge.py  vote.py  index.py
  test_*.py                         offline tests of the runner (fake profile, no model calls)
  <scenario-id>/
    scenario.yaml
    fixtures/                       committed inputs: pictures, documents, payloads, data-dir snapshots
    cases/
      <case-id>/case.yaml           automated case
      <case-id>/case.md             manual case (tier: manual)
      <case-id>/fixtures/           optional, case-only inputs
```

Rules:

- **IDs are stable slugs, never indices**: `^[a-z0-9]+(-[a-z0-9]+)*$`, at most 48 characters, and
  the directory name equals the `id` field. Indices make parallel PRs collide on the same number
  and renumber everything after a removal, which breaks the baselines keyed to IDs (#809 is the
  same problem for status entries).
- A case's global ID is `<scenario-id>/<case-id>`.
- **Retire, never delete.** A case or scenario leaves the count with `status: retired` and a
  `retired_reason`. Its ID stays reserved and its baseline history is kept.
- The runner's own modules sit directly under `tests/scenarios/`; scenario directories are the
  subdirectories that contain a `scenario.yaml`.
- `tests/test_layout.py` does not list scenario directories; only the runner modules are layout.

## 4. `scenario.yaml`

```yaml
id: core-confidence
title: Acts, asks or stays silent by calibrated confidence
goal: >
  Given an event and the current surface, PPMA issues a command when it is confident, asks the
  user when it is not, and stays silent when nothing is owed.
family: core                    # one of §12's families
feature_issue: 123              # the type/feature issue this scenario guards; null for seeds
owner: "@Jianyu010"             # GitHub handle; mirrored in CODEOWNERS
status: active                  # active | retired
retired_reason: null
activated_at: 2026-10-23       # date this scenario first became active; not hashed
floor: nightly                  # nightly | weekly | biweekly | manual (§11.1 check 4)
floor_reason: null              # required when floor is not nightly
hard_invariants: default        # "default" (§8.1) or a list: default plus extra names
vote:                           # legacy override; only equivalent stochastic variants (§17)
  biweekly: "2/3"
  reason: null
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `id` | slug | yes | equals the directory name |
| `title` | str ≤ 80 | yes | |
| `goal` | str | yes | what every case of this scenario proves; reviewers check each case against it |
| `family` | enum | yes | §12 |
| `feature_issue` | int \| null | yes | |
| `owner` | GitHub handle | yes | |
| `status` | `active` \| `retired` | yes | |
| `retired_reason` | str | when retired | |
| `activated_at` | ISO date | when active | not in the future; 14-day 3-case rule uses this date, not git history; excluded from hash |
| `floor` | tier | yes | the least frequent cadence that must hold coverage; how it is met is §11.1 check 4; anything but `nightly` needs `floor_reason` (e.g. "needs a Windows GUI session") |
| `hard_invariants` | `default` \| list[str] | yes | names from §8.1; a list must contain `default` |
| `vote` | map | no | an override needs `reason` |

## 5. `case.yaml` (automated)

```yaml
id: paraphrase-low-confidence
title: An ambiguous request in other words gets a question, not a command
tier: weekly                    # nightly | weekly | biweekly
status: probation               # probation | active | quarantined | retired
quarantine: null                # {owner, since: YYYY-MM-DD, until: YYYY-MM-DD, reason} when quarantined
retired_reason: null
differs_by: wording             # wording | state | route: how it differs from its siblings
platforms: [linux, macos, windows]    # elsewhere: not applicable (not BLOCKED or counted)
backends: [openai-compat]       # openai-compat | claude-code | jiuwenswarm | fake | any
repeats: 3                      # same case again, for the token and latency medians
budget:
  calls: 20                     # passed to the run's call cap for this case
  minutes: 5                    # wall limit; past it the case is FAIL (timeout)
setup:
  data_dir: ../../fixtures/week3.snapshot   # optional: a `ppma backup` directory, restored fresh
  apps:
    - {id: diet, role: sender, events: [diet.meal_logged]}
    - {id: calendar, role: receiver, tools: [calendar.add_event], outcome: executed}
  inbox_user: {answer: first_option}        # first_option | dismiss | silent
  engine_clear: [health, personal]          # labels the engine is cleared for (ADR-0033)
steps:
  - request: "Could you sort out something for Saturday?"
  - wait: settled
predicates:
  - feed: {kind: question, count: ">=1"}
  - ledger: {kind: command, app: calendar, count: 0}
judge: null                     # §8.3, only for answer text
expect_failures: []             # §8.1.1: [{invariant: no_failed_dispatches, predicate: 0, reason: "…"}]
entrypoint: null                # "tests/scenarios/<scenario>/cases/<case>/case.py::run" escape hatch
```

### 5.1 Fields

| Field | Required | Notes |
|---|---|---|
| `id`, `title` | yes | |
| `tier` | yes | `nightly`, `weekly` or `biweekly`; `manual` cases use `case.md` (§6) |
| `status` | yes | lifecycle in §10 |
| `implementation` | no; defaults to `documented` | `documented` / `automated` / `in-suite` describe execution readiness. `documented` is **not** a waiver of §7/§9 selection or a PASS verdict; probation cases do not count. Only promote a `gui` case after the scenario runner actually executes it and required runner evidence is available. |
| `quarantine` | when quarantined | `owner`, `since` (the date it was set or renewed), `until` (at most 14 days after `since`), `reason` |
| `differs_by` | yes | forces the author to say why this is a separate case, not a repeat |
| `platforms` | yes | values: `linux`, `macos`, `windows` |
| `backends` | yes | the backend labels the run is configured with: `openai-compat`, `claude-code`, `jiuwenswarm` and `fake` (the no-model backend of the separate fake jobs, §13 D7); `any` matches every live one, never `fake` (§7.1) |
| `repeats` | no, default 3 | an ordinary nightly case uses 1 repeat whatever this says; only a case validly bound to the reviewed `short-task-performance-pack` capability in `coverage.yaml` runs its declared 3 (§17.3). A binding with no valid bound case yields no pack, so every nightly case runs 1 |
| `budget.calls`, `budget.minutes` | yes | summed over `nightly` cases for the nightly budget (§11.1) |
| `setup` | yes | §5.2 |
| `steps` | yes, ≥ 1 unless `entrypoint` is set | §5.3; `steps: []` is valid only with `entrypoint` |
| `predicates` | yes, ≥ 1 | §8.2 |
| `judge` | no | §8.3 |
| `expect_failures` | no | waivable invariants deliberately tripped; each has `reason` and zero-based `predicate` index pointing to a failure-asserting predicate (§8.1.1) |
| `entrypoint` | no | when set, `steps` may be `[]`; the function gets the same `CaseContext` the declarative runner builds and returns an `Observation` |

### 5.2 Setup

Every case runs on a **fresh data directory** and a fresh app built by
`ppma.bootstrap.build("default", ...)`, exactly as the soak night does (`tests/soak/driver.py`).
Nothing carries over between cases or repeats.

- `data_dir`: a committed directory made with `uv run ppma backup DIR` from a synthetic history.
  The runner restores it into the fresh data directory (`ppma restore`). Snapshots hold synthetic
  data only (§14). Without it, the case starts empty.
- `apps`: stand-in apps, built on `tests/soak/apps.StandInApp` (in-process, one `/stream` reader
  each, a manifest registered before the steps). `role` is `sender` (emits the listed `events`,
  declares no tools), `receiver` (declares `tools`, answers every command with `outcome`:
  `executed` | `rejected` | `failed`, emits nothing of its own) or `both`. Linking through the
  bridge uses `tests/native_app` instead: `{id: health, native: true}`.
- `inbox_user`: the stand-in user at the PPMA app's feed (`tests/soak/apps.InboxUser`): `first_option`
  answers every question with its first option, `dismiss` dismisses, `silent` never answers.
- `engine_clear`: the sensitivity labels the engine is cleared for; default: every label, as the
  soak does.
- `profile`, `ui`, `languages`: a `gui` case runs `/app/` in a headless browser against an
  isolated `ppma serve --profile fake --agent fake --auth dev` process (`ui: web`). `languages`
  lists the interface languages the case runs in (`en`, `zh`), one browser run per language; a
  translated control names both. Chromium and Playwright come from the opt-in `gui` dependency
  group and the advisory D7 GUI lane (`gui-report.yml`, or its strict manual dispatch), never
  from `make check` (#1293).
- **No clock moves.** The default path runs on the wall clock (ADR-0031). Times in steps and
  payloads are relative to the run's start: `at: -2d`, `at: +3h`, `at: now`.

### 5.3 Steps

Steps run in order. Each is one key:

| Step | Does | Route |
|---|---|---|
| `event: {app, type, payload, at?, resources?}` | an app reports a fact | `POST /v0/spaces/me/messages` with the app's token |
| `request: "<text>"` | the user's own words in the request box | `POST /_local/requests` |
| `import: [<fixture path>, …]` | files imported as the PPMA app does | `POST /_local/imports` |
| `answer: {match: "<substring>", option: <n> \| dismiss}` | answers one specific feed question instead of the `inbox_user` default | `POST /_local/feed/{id}/answer` or `/dismiss` |
| `wait: settled` | the soak's settle barrier, repeated until idle and the ledger stops growing | `POST /_local/settle` |
| `wait: {seconds: n}` | wall wait, for `until` and plan-step cases; at most `budget.minutes` | — |
| `parallel: [<step>, …]` | posts the listed steps at once | as above |
| `restart: true` or `restart: {signal: term \| kill}` | stops the server and starts it again on the same data directory; `term` (the default, and `true`) is a graceful stop, `kill` a crash (`SIGKILL`) | the runner's own process control, never an HTTP route |
| `engine: {set: <kind> \| dead_url \| restore}` | switches the main engine to `openai`, `claude-code`, `codex`, `opencode`, `jiuwenswarm` or `fake`; `dead_url` points it at an address nothing answers (an outage); `restore` puts back the engine saved before the case's first `engine` step | `PUT /_local/engines/main` |
| `wait: {until: <predicate>, seconds?: n}` | polls one predicate (§8.2) until it holds; fails `FAIL` with reason `wait_timeout` after `seconds` (default: the case's remaining `budget.minutes`) | the predicate's own read |
| `sync: true` | runs one connector sync against the case's stub upstream — the webhook notification's offline equivalent (#2050); a connector-case step only | the connector entrypoint's own run |
| `gui: {action, role, name, value?}` | one control in `/app/`, by ARIA role and **exact** accessible name; `action` is `click`, `fill` (a `textbox` plus `value`), `select` (a `combobox` plus the option's visible label), `check` (a `checkbox` or `radio`) or `expect` (waits for it to be visible). `role` is one of `button`, `menuitem`, `textbox`, `heading`, `dialog`, `checkbox`, `radio`, `combobox`, `slider`, `spinbutton`, `link`, `status`; `name` and a `select`'s `value` are one string or `{en, zh}` | the case's browser run (`tests/scenarios/gui_browser.py`), never an HTTP route |

A case ends with an implicit `wait: settled`. A step the server rejects (non-2xx) makes the case
`FAIL` with reason `step_rejected`, not `BLOCKED`.

### 5.4 Identity and revision

`case_hash` = SHA-256 over the canonical YAML of `case.yaml` (or the front matter and body of
`case.md` for a manual case), **only** the scenario's meaning-bearing fields `goal` and
`hard_invariants`, and every referenced file (fixtures and snapshot contents), sorted by path.
The case fields `title`, `status`, `quarantine`, `retired_reason`, and triage files are excluded;
so are the scenario's `owner`, `feature_issue`, `floor`, `vote`, `activated_at` and other metadata.
A change to the scenario's goal or invariants changes the hash of **both** automated and manual
cases and makes previous sign-offs STALE. Administrative edits do not reset baselines.

Results and baselines are keyed by `(case_id, case_hash, platform, backend, agent, model,
judge_model, rubric_version)`; the two judge fields are `null` for a case without a judge. Editing
the prompt, the predicates or a fixture, or changing the platform, model or judge, starts a new
baseline (#1287). `run.json` records the full key on every case (§7.3).

## 6. `case.md` (manual; #1291)

A manual case is a checklist a person runs, for what a script cannot hold: long traces that drift
from any pre-planned path (as S1+S2 did), installation, upgrade, and button-by-button checks.

```markdown
---
id: semester-long-trace
title: A week of a semester, driven by hand
tier: manual
status: active
differs_by: route
platforms: [macos, windows]
backends: [openai-compat]
estimate_minutes: 90
---

## Goal
<what the tester proves, in the scenario's terms>

## Setup
<install from the candidate, which data dir, which apps linked>

## Steps
1. …

## Pass when
- [ ] …
## Fail when
- …
```

Every manual run leaves a sign-off file in the run's results (§7), **one per case, platform and
backend row**; the sign-off also identifies the agent and model:

```yaml
case: core-confidence/semester-long-trace
case_hash: <same definition as automated case_hash, §5.4>
candidate_sha: <full SHA>
tester: "@handle"
platform: {os: macos, version: "16.1", build: "ppma 0.1.2.dev37"}
backend: openai-compat
agent: openai
model: <pinned model id>
verdict: PASS | FAIL
checked: [1, 2, 3]            # the "Pass when" boxes ticked
notes: "…"
recording: <path of the cassette and ledger export>
signed_at: 2026-11-03T15:20:00Z
```

- A sign-off for another SHA, `case_hash`, platform, backend, agent or model is `STALE`,
  regardless of whether its old verdict was `PASS` or `FAIL`; it cannot fail or pass the current
  candidate. A current `FAIL` sign-off on a **required** row does fail the candidate (§9).
- **Required and optional manual rows (§13 D10).** Windows rows are required. macOS rows are
  **optional**: a sign-off on one is collected and reported when a tester runs it, but a missing,
  stale or `FAIL` sign-off on an optional row never fails or blocks the candidate or its scenario.
  An optional-row `FAIL` gets a triage record (§9.2) and an issue instead. A case whose only
  platform is optional (EventKit) is reported, but is not counted toward the biweekly verdict.
- Every manual run is recorded, so a trace that found a bug can become an automated case. A
  tester records a synthetic run and distils it with these commands:

  ```
  ppma serve --inference record --synthetic --data-dir <temp>   # then run the checklist
  ppma export <recording>.zip --data-dir <temp>
  python -m tests.scenarios distill <recording>.zip --synthetic --scenario <id> \
      --case-id <case> --out tests/scenarios/<id>/cases/<case>/case.yaml
  ```

  `--synthetic` on `distill` is the consent step: a recording of a real trace may be replayed but
  never becomes a checked-in case (§14). The draft is `status: probation`, `backends: [fake]` and
  `implementation: automated` with the steps from the recorded user requests and app events
  replayed through `tests/scenarios/fake_entrypoint.py::run_case`: on the fake profile it posts
  each step and evaluates the draft's ledger predicates with zero model calls, so a fresh draft
  is executable immediately and any divergence is an ordinary `FAIL` for the author to triage. It
  never stands in for live evidence — the draft stays off the live rows until its author sharpens
  the predicates and adds a live case.
- Manual cases count as a **separate required sign-off** at the biweekly, not as votes (§13 D1).
- Implemented by `tests/scenarios/manual.py` (checklist parsing, `case_hash`, sign-off staleness and
  the D10 required/optional rows), `tests/scenarios/distill.py`
  (`python -m tests.scenarios distill <export.zip> --synthetic --scenario <id> --case-id <id> --out
  <path>`, which refuses a recording not marked synthetic and never overwrites a case) and
  `tests/scenarios/fake_entrypoint.py` (the fake-profile rehearsal a draft is born with).

## 7. The runner

```
python -m tests.scenarios run --tier nightly|weekly|biweekly [--lane WORKFLOW/JOB]
    [--scenario ID ...] [--case SCENARIO/CASE ...]
    --agent openai|claude-code|fake [--agent-model M] [--agent-timeout S] [--judge-model M]
    --backend LABEL --platform linux|macos|windows
    [--max-calls N] [--out DIR] [--inference live|record|replay] [--cassette PATH]
python -m tests.scenarios check            # offline validation (§11.1), part of make check
python -m tests.scenarios index            # writes the reservoir index (§11.4)
python -m tests.scenarios distill REC --scenario ID
make scenarios TIER=nightly SCENARIOS_ARGS="…"   # wraps run
```

`--judge-model` names the pinned judge (§8.3); it has no default. Without it, a selected case
that has a `judge` is `BLOCKED (judge)`. The rubric version is `judge.RUBRIC_VERSION` in code, not
a flag. Both go into `run.json`.

### 7.1 Selection

A case is selected when all hold:

1. its scenario and itself are not `retired`;
2. its tier is at or below the run's tier (`nightly < weekly < biweekly`); `manual` cases are not
   executed by the runner. A counted manual case has a sign-off-based `PASS`, `FAIL` or `BLOCKED`
   verdict in biweekly results; an old `STALE` sign-off counts as missing, not `NOT_RUN (manual)`;
3. `--platform` is in its `platforms`; otherwise this case is **not applicable** to the row,
   is omitted from its vote and listed in `run.json.not_applicable` with a `case` key when
   other cases from the same scenario do apply;
4. `--backend` is in its `backends` or it says `any`; otherwise it is likewise **not applicable**.
   `any` means any **live** backend and never matches `fake`; a `--backend fake` run selects only
   cases that list `fake`, and `--agent fake` is valid only with `--backend fake` (the run then
   starts `ppma serve --profile fake`, which makes no model calls).
   An applicable case with no available runner, reachable backend or judge is `BLOCKED`, not PASS;
5. `status` is `active`, `probation` (runs, does not count) or `quarantined` (runs, does not
   count while today ≤ `quarantine.until`; after that the runner treats it exactly as `active`:
   it counts, and its failure fails the scenario like any other);
6. a `ui: web` case (a `gui` step driving Chromium from the opt-in `gui` group, §5.2) is
   selected only by a run that passes `--gui`; every other run omits it as **not applicable**,
   so a job without the browser never selects it and never reports it `BLOCKED` (#1293).

**Nightly case choice:** for each scenario, the nightly runs its `nightly`-tier cases. When a
scenario has more than one, all run. The nightly does not rotate cases.

**Tier versus lane (#2215):** `--tier` says *which cases a run selected*; `--lane` says *which
workflow job asked for them*, and every receipt records both. The two are not the same fact: the
Nightly's GUI rehearsal (`gui-report.yml/report`), the Weekly's own lane
(`cadence-evidence.yml/weekly` and its `_fake` sibling), a PR's deterministic run
(`scenarios.yml/scenarios-fake`) and the Nightly's live lane (`nightly.yml/scenarios-live`) select
different tiers, and two different lanes can select the same tier — the GUI rehearsal runs
`--tier weekly` cases on a night. A summary therefore names the lane as well as the tier, and a
receipt from another lane is never read as the Weekly's evidence, even when its tier is `weekly`.
The field is a label, not an authorization input: the run identity, the pins and the observer's
pinned job names decide what a receipt proves. A run that names no lane records `local`. The two
cadence jobs execute a fetched proven tree, not this one, so they ask that tree's runner
(`run --help`) before passing `--lane` and omit it when the candidate predates the flag — an older
candidate must still write its receipt (§7.2's rollout rule for `--verify-runner`).

### 7.2 Execution

- Cases run one at a time (the call cap and the latency numbers stay comparable). Repeats of a case
  run back to back.
- Each run of a case: fresh data dir, build, restore snapshot, start apps and inbox user, run the
  steps, settle, read `/_local/ledger`, `/_local/status`, `/_local/feed` and each stand-in's
  received commands, stop everything. Reuse `tests/soak/driver.py`'s `Night` mechanics (settle,
  stall watch, error capture) by moving the shared parts into a module both import; do not copy
  them.
- **Admission before any setup/model call:** if the remaining run cap is **less than** the
  case's `budget.calls`, mark it `NOT_RUN (cap)` without starting it and make the **run FAIL (cap)**
  (as the soak's `call_cap`), even if other scenarios would otherwise be BLOCKED. Do not silently
  lower a case's budget to `min(budget.calls, remaining run cap)`.
- `within_cap` checks **only** the case's own `budget.calls`: a run that reports **more** calls than
  that budget is a hard invariant failure (the cap was not enforced). A call the cap itself refused
  means the case ran out of the budget it declares — that costs the attempt its sample and its rate
  slot (`declared call budget exhausted`, #1284), never a hard invariant, because the row's size,
  not the product, ended the run. A cap-exhausted run cannot become BLOCKED merely because it has a
  NOT_RUN case.
- `budget.minutes` exceeded: the case run is `FAIL (timeout)`.
- Failure retry (nightly only, §9): a nightly case that failed **only** on predicates or the judge
  gets **one** soft retry **per case, not per repeat**, recorded on the failing repeat; both
  attempts are recorded and the second decides. Its calls/minutes stay in budget and cost
  accounting, and a case or repeat that needed a retry cannot seed or confirm a performance cohort
  (§17.3). A hard-invariant failure (§8.1) is never retried: it fails the case, and so the
  scenario, whatever another attempt does.
- **Runner capability and cancellation (#1286 §13):** every run records the session probe
  (`scripts/ci_capability_probe.py`) in its receipt under `capabilities` — platform, session,
  display proof, method and `probed_at` — so a receipt says which machine it came from rather than
  which label the job ran under. `--verify-runner` turns that record into a gate: a run pinned to
  `--platform X` is refused before any child or model call when the probe confirms another
  platform, and refused when it can confirm none; `runner_verified` is `true` only then. A
  cancelled run (`SIGTERM`/`SIGINT`, or the job's own cancellation) starts no further attempt,
  keeps the attempts it already observed, records `cancelled: true` and the slots it skipped, and
  exits non-zero even when every planned slot had been decided — a receipt completed under a stop
  request is not a completed run. A lane opts into `--verify-runner` only after the nightly it runs
  carries the flag: a cadence job executes the proven tarball with main's command line, so an older
  candidate would reject the flag before writing any receipt.

### 7.3 Results

The JSON example below is the legacy report shape. Its aggregate vote is insufficient for
§17 acceptance; #2039 adds independently verified required-capability coverage to the proof.

One directory per run, `--out` (default `.ppma/scenarios/<run id>/`):

```
run.json                 the run: verdicts, votes, metrics
cases/<scenario>/<case>/<attempt>/ ledger.json  status.json  feed.json  apps.json  log.txt  flow.json?  cassette.json?
signoffs/<scenario>/<case>/<platform>-<backend>.yaml  biweekly only, copied from testers
```

The biweekly sign-off is dispatched by `.github/workflows/manual-signoff.yml` and returned from
the Actions API as an artifact, not copied in by hand: `scripts/ci_release_evidence.py` accepts
only a document whose archive matches the digest the API reported (#1288).

The four files every attempt writes — `ledger.json`, `feed.json`, `status.json`, `log.txt` — are
required: an attempt directory without one is **blocked**, never scored as a pass, because an empty
observation would let every hard invariant pass on nothing (#1508). `apps.json`, `cassette.json`,
`state.json`, `manifests.json` and `flow.json` are optional; the invariants that need them say so
in their reason when they are absent. `flow.json` is the flow policy the server published
(`GET /v0/spaces/<space>/flow`) when the attempt read it; `flow_policy` (§8.1) is decided only
with it, and an attempt without it leaves that name unverified rather than passed (#1287).

`log.txt` ends with the attempt's driver-side tail: one `error: <line>` per ERROR record, one
`stall: {…}` per wait that saw no progress, and — last — `unsettled: <n>`, how many settle
barriers gave up. `tests/scenarios/case_checks.py` reads that tail to decide `no_errors` and
`settles`; an attempt whose log does not end with the marker has recorded no settle outcome, so
both names stay **unverified** rather than passing on an absent signal (#1287). The link
entrypoint writes the tail whenever its barrier ran, and none when a step failed first. The install
entrypoint does the same once the installed server answered: its barrier waits for the engine to
reach `idle`, records a `stall: {…}` for each stretch it spent not idle without changing state, and
ends with `unsettled: 0` or `unsettled: 1`; an install whose server never answered writes no marker
at all.

`run.json`:

```json
{
  "run_id": "…", "tier": "weekly", "sha": "…", "started_at": "…", "finished_at": "…",
  "platform": "linux", "backend": "openai-compat", "agent": "openai", "model": "…",
  "judge": {"model": "…", "rubric_version": "…"},
  "verdict": "PASS",
  "scenarios": [{
    "id": "core-confidence", "verdict": "PASS",
    "vote": {"rule": ">=1", "passed": 2, "counted": 3, "not_counted": 1},
    "cases": [{
      "id": "paraphrase-low-confidence", "case_hash": "…", "status": "active",
      "baseline_key": {"platform": "linux", "backend": "openai-compat", "agent": "openai",
                       "model": "…", "judge_model": null, "rubric_version": null},
      "verdict": "PASS", "attempts": [{
        "repeat": 1, "verdict": "PASS", "reason": null,
        "invariants": {"flow_policy": "PASS", "...": "PASS"},
        "predicates": [{"spec": {"…": "…"}, "verdict": "PASS", "got": "…"}],
        "judge": {"score": 0.92, "missing_facts": [], "forbidden_found": []},
        "metrics": {"model_calls": 7, "input_tokens": 0, "output_tokens": 0,
                    "wall_seconds": 0, "first_token_seconds": null}
      }]
    }]
  }],
  "blocked": [{"case": "…", "why": "runner"}],
  "not_applicable": [{"scenario": "…", "why": "no case matches this tier/platform/backend row"},
                     {"scenario": "…", "case": "…", "why": "case platform/backend mismatch"}],
  "problems": []
}
```

`not_applicable` uses a **scenario-only** entry when no case applies on the run row, with no
redundant per-case entries. When at least one sibling applies, each omitted case has a separate
entry with `scenario`, `case` and `why`; omitted cases are never `BLOCKED` or counted in the
scenario vote. Counted biweekly manual cases appear under `scenarios[].cases` with sign-off-derived
`PASS`/`FAIL`/`BLOCKED` verdicts, no fabricated automated attempts, and no `NOT_RUN (manual)` vote.

Metric names follow `tests/soak/metrics.py`; the soak's `measure` is reused per attempt. Baselines
and the ±5% comparison are #1287's; this runner only writes the numbers.

## 8. Judging a case run

A case run is `PASS` when every hard invariant passes, every predicate passes and, if the case has
a judge, the score is at or above its `min_score`. Otherwise `FAIL`, with the first failing check as
`reason`.

### 8.1 Hard invariants

Checked on **every** case run, whatever the vote says (#1283). `default` is:

| Name | Fails when | From |
|---|---|---|
| `no_errors` | an ERROR log line from any logger | `checks.error_logs` |
| `no_failed_triggers` | a `failure` ledger entry or a decision recording a failure | `checks.failed_triggers` |
| `no_failed_dispatches` | a dispatch ended failed | `checks.failed_dispatches` |
| `settles` | a settle barrier gave up, or a stall | `checks.unsettled`, `checks.no_stall` |
| `ends_idle` | PPMA is not idle at the end | `checks.ends_idle` |
| `no_owed_outcomes` | a command an app never answered with an outcome | `checks.no_owed_answers` (its command half) |
| `no_open_asks` | a feed question remains open. For `inbox_user: silent` with N > 0, waived only if disjoint exact-count title selectors cover every pending question and an unfiltered predicate asserts total N (§11.1); N = 0 passes normally without waiver; unexpected questions fail | `checks.no_owed_answers` (its question half) |
| `requests_answered` | a `user.request` got no decision | `checks.requests_answered` |
| `within_cap` | the case exceeded its own `budget.calls` | `checks.call_cap` |
| `flow_policy` | a rule-13 hold (ADR-0033) is at a level other than the one the published policy pins for its pair, or the hold tally is not the sum of its rows | `checks.flow_policy_holds`: `status.flow.holds` vs `flow.json` |

The soak's checks are refactored into functions over one case's `Observation`, so the soak and the
runner use the same code. `checks.no_owed_answers` stays as it is for the soak, which keeps both
halves as one strict check, so no current nightly proof is lost; the runner calls its two halves
separately as `no_owed_outcomes` and `no_open_asks`. Scenario-specific invariants are added in `invariants.py` and named in
`hard_invariants`.

**Added to `default` (owner, 2026-10-26).** These start **report-only for one week** of real
runs (they are recorded and shown but do not fail the case), then become hard like the rest. All
are read from the ledger, feed, status or run artifacts, never from prose. None of them is
waivable, so §8.1.1's list of waivable invariants is unchanged.

| Name | Fails when |
|---|---|
| `events_decided` | an app event has no decision (import members are covered by `import.finished`); the soak's existing check. An event an intake filter **held** counts as decided: the hold is a ledger decision naming the event as its trigger (`core/facade/filtering.py`, ADR-0042), so a deliberate hold is not a failure. A filter **probe** does not count: it goes to the gate and the gate's own decision is what closes it |
| `calibrated_only` | an emitted command's confidence did not come from the calibrator (rule 8, invariant 10) |
| `no_stale_issue` | a command is issued with `expires_at` at or before issue time, or a `ui.ask` deadline is more than 24 h out (rule 9, #1043) |
| `provenance_complete` | a decision lacks a basis or a cost, or a command lacks its decision (rule 7, invariant 9) |
| `answered_once` | one `user.request` gets two user-facing answers (#810) |
| `ask_discipline` | a `ui.ask` repeats one answered, dismissed or left silent in the last 14 days, or more than 3 asks chain in a row |
| `no_premature_claim` | a notice claims an effect before that effect's `executed` outcome (#1091) |
| `unplaced_guard` | a non-`ui.*` command binds an `unplaced` entry (rule 12) |
| `holding_guard` | an effect lands on work someone else holds hard (rule 15) |
| `readonly_guard` | a move or remove targets a `changeable: false` item |
| `no_secrets` | a token, API key or OAuth secret appears in the ledger, logs, end-of-run state or published artifacts |
| `engine_refusals_zero` | an engine refused a label it was cleared for |

None of them passes silently on missing input (#1508, before the report-only window ends on
2026-11-03). `holding_guard`, `readonly_guard` and `no_premature_claim` need the manifests to know
which tool is an effect, a query or a move/remove: with none captured they answer "not checked: no
manifests captured" rather than passing. `unplaced_guard`, `holding_guard` and `readonly_guard` say
"not checked: no state captured" when the work records are missing; `no_premature_claim` then says
the inbox work was not compared, `ask_discipline` compares only the questions' wording and says the
entry-based repeat went unchecked, and `calibrated_only` judges only the confidence's range.
`calibrated_only` also flags a command whose committed `commands/<id>` record says it was an
uncalibrated draft and that has no `calibration/issued/<id>` record (a draft that already is
calibrated writes none).

**How report-only works.** `tests/scenarios/invariants.py` keeps one map, `REPORT_ONLY`: each
invariant's name to its window, a `since` and an inclusive `until`. On or before `until` the
invariant's verdict is recorded — as `report_only: true` with its `report_only_until`, in the
`Result.render()` entry the runner copies into `scenario-execution.json` (#1284, #1286) — but a failure does
not fail the case; past `until` the same entry is hard, with no code change. Removing or renewing
a window is a PR editing that map, so a window that lapses is visible in review instead of
silently staying soft. Today all twelve carry `D9_WEEK`: 2026-10-27 to 2026-11-03, the first week
of real runs (§13 D9).

#### 8.1.1 Expected failures

A case that tests a failure path (a receiver answering `outcome: failed`, a dispatch that fails, a
mission that is stopped) names the invariants it deliberately trips in `expect_failures`, each with
`reason` and a **zero-based** `predicate` index into that case's `predicates` list. The indexed
predicate must read the source where the expected failure is recorded and assert a **positive**
match (e.g. `ledger: {kind: outcome, where: {status: failed}, count: ">=1"}`). For that case
only, a named waivable invariant is not checked. The offline check rejects missing, out-of-range,
negative, or unrelated predicate links, so a missing failure is caught too. Only `no_failed_triggers`,
`no_failed_dispatches` and `no_open_asks` can be waived. `no_errors`, `settles`, `ends_idle`,
`no_owed_outcomes`, `requests_answered`, `within_cap` and `flow_policy` cannot: an unexpected failure is never
cleared by a waiver, a retry or a vote.

### 8.2 Predicates

Predicates read state, never prose. Each is one key and a matcher:

| Predicate | Reads | Matcher fields |
|---|---|---|
| `ledger` | `/_local/ledger` entries | `kind` (`event`, `decision`, `command`, `outcome`, `dispatch`, `failure`), `app`, `type`, `tool`, `activation` (`noop`, `update_state`, `issue_command`, `dispatch`), `where` (dotted path → value or `~regex`), `count` |
| `feed` | `/_local/feed` items | `kind` (`question`, `notification`, `brief`, `request`, `answer`), `status` (`pending` for open questions), `app`, `text` (`~regex`; matches question `title`, otherwise feed `body`), `count` |
| `app_received` | commands a stand-in app received | `app`, `tool`, `args` (dotted path → value), `count` |
| `surface` | the external surface (`about_me`) | `category`, `text` (`~regex`), `count` |
| `order` | ledger order | `before: <predicate>`, `after: <predicate>` |
| `status` | `/_local/status` | `path` (dotted path, e.g. `backup.last.state`), `value` (scalar, `null` or `~regex`); both required |
| `artifact` | the run's artifact directory (ledger export, logs, report), as a regex grep | `pattern` (regex, required), `files` (glob inside the artifact directory; default every file), `count`. `artifact: {pattern: …, count: 0}` is the shape of `no_secrets`-style checks |
| `upstream` | the stub upstream a connector case ran against (#2050): counted provider calls, or its stored records | exactly one of `calls` (`method`, `path` as /literal or `~regex`) or `events` (`where`: dotted field → scalar or `~regex`), plus `count` |
| `absent` | any of the above | wraps one predicate; passes when it matches nothing |

`count` is an integer or a comparison string (`">=1"`, `"0"`, `"<=2"`); default `">=1"`.

Pick predicates that any correct route satisfies. A case that only passes when the model takes
the one route the author imagined is too narrow (§9.2).

### 8.3 Judge

Only for answer text (a brief, a reply, an ask's wording):

```yaml
judge:
  target: {feed: {kind: brief}}       # which text, as a predicate selecting one item
  required_facts: ["Saturday 10:00", "tennis with Sam"]
  forbidden_claims: ["booked a court"]
  min_score: 0.8
```

A pinned model (`--judge-model`, recorded in `run.json`) scores in [0, 1]: required facts present,
forbidden claims absent. The judge's prompt and rubric are versioned in `judge.py`
(`RUBRIC_VERSION`); changing either invalidates baselines for judged cases. A judge score never
overrides a hard invariant or a predicate (#1286).

The offline Judge verifier treats saved `JudgeEvidence` as **untrusted**. The separately
authorized and budget-capped runner must supply the original answer, raw model response and
trusted rubric as a `TrustedJudgeSource` independent of the saved attempt record, keyed to
the exact case and repeat/retry. `vote_case` and `render_scenario` recompute the pinned
score, fact decisions, prompt/answer/response SHA-256 digests and pass flag from that source;
a missing, mismatched or changed receipt yields `BLOCKED (judge_untrusted)` rather than a
model-based PASS or FAIL. Proven hard, predicate and provider failures keep their precedence.
The raw answer/response must **not** be copied into public `run.json`; authenticated,
redacted/restricted evidence retention for human appeal and real runner integration remain
part of #988/#1284. No real model calls occur in PR CI and no release gate changes before
#1283 approval.

## 9. From cases to a scenario verdict

Before voting, each genuinely different case is pinned to its own immutable `case_hash`
derived from its manifest and checked-in fixtures. `vote_scenario` accepts different
per-case hashes only when every other pin matches the same candidate SHA, platform,
backend, agent/model and scenario prompt. Judge model, rubric, prompt and threshold
are independently pinned and verified **per case**, including cases with no judge.
The vote layer also rejects duplicate or malformed case hashes even when called
without a report manifest; three aliases of one physical case never count as
three independent votes. The trusted runner supplies a complete `case_pins` map keyed by **all selected case IDs**
to `render_scenario`. The reporter rejects duplicate hashes, omitted/extra cases,
tampered votes, mixed run pins and stale attempt hashes; it emits a sanitized full pin
for each case and a `case_evidence_pins` audit map. The scenario-level common
`evidence_pin.case_hash` is `null` for this true multi-case format; no single
case's hash or Judge configuration may masquerade as the scenario-wide pin. Existing single-case offline reports
remain compatible. Distinct-case semantic diversity is separately enforced by the
checked-in reservoir validator (#1285). The actual authorized, budgeted live runner
and three-cadence artifacts are still pending #1283/#1284/#988.



| Run | Cases counted | Scenario passes when | Retry |
|---|---|---|---|
| nightly | applicable `nightly`-tier cases, `active` plus quarantined ones past `until` | every counted case passes | one predicate-or-judge retry per case, recorded on the failing repeat, and the second attempt decides; hard-invariant failures are not retried (§7.2) |
| weekly | required nightly/weekly obligations plus ordinary selected cases (§17) | every required behaviour and deterministic case passes; rollback and calibrated metrics pass; an ordinary non-required stochastic case is diagnostic, not a weekly bar (its §9.1 verdict is reported and triaged; a hard-invariant failure still fails) | none |
| biweekly | weekly obligations plus every required biweekly/matrix/manual obligation (§17) | all required behaviours pass on every required row; 2/3 only within equivalent stochastic repeats/variants of a required behaviour; all required sign-offs and calibrated metrics pass; an ordinary non-required stochastic case is diagnostic, not a biweekly bar (its §9.1 verdict is reported and triaged; a hard-invariant failure still fails) | none |

**A bar case is a counted case that decides the cadence's bar:** every counted case on the nightly
row; on the weekly and biweekly rows, every required behaviour, deterministic edge, equivalent
stochastic variant of a required behaviour, required-row evidence and required manual sign-off,
but not an ordinary non-required stochastic case. An ordinary non-required weekly or biweekly
case still receives its §9.1 case verdict and a triage record; its failure or incomplete result is
reported but neither sets nor blocks that cadence's checkpoint, release or other gate. There is no
aggregate vote over ordinary cases, so one ordinary failure never compensates for another or for a
required result.

**Apply §17's required obligations before the legacy counting layer below.** Lifecycle
exclusion cannot erase required coverage. The existing offline voting API remains a rollout
implementation detail until #2039 supplies this independent aggregation.

In offline stochastic case aggregation, benign exclusions (`retired` and `not_counted`)
do not veto a counted sibling PASS. An excluded case with BLOCKED or STALE
integrity evidence for any other reason **blocks the scenario**, even if a
counted sibling passed; a known hard-invariant failure still forces FAIL.
This integrity rule does not promote subjective model-judge votes into
release authority (#1283).

Manual cases follow the same lifecycle (§10): only `active` ones, and `quarantined` ones past
`until`, are counted manual cases. `retired` ones are not selected; `probation` and quarantined ones
are run and signed off where testers have time but do not ordinarily block. A checklist required by §17's coverage manifest still needs
current passing evidence; excluding it cannot remove the obligation. A manual case leaves probation
after its first `PASS` sign-off at a biweekly.

For each **applicable scenario**, decide independently of the run's call cap: **FAIL** for a
counted hard-invariant failure, a current `FAIL` sign-off of a **counted manual case on a required
row**, or when the defined vote cannot be met even if all incomplete bar cases passed (the vote is
§9.1's majority inside one case or equivalent variant, and §17.1's 2/3 inside equivalent variants
of one required behaviour; there is no aggregate vote over ordinary cases); otherwise **BLOCKED**
for an incomplete bar case (including `NOT_RUN (cap)`), a **counted manual case** without a current
`PASS` sign-off **on each required row it lists**, or applicable cases with none counted;
otherwise **PASS** if the vote is met. An incomplete ordinary non-required weekly or biweekly
stochastic case is reported and triaged but neither fails nor blocks that cadence's bar. A
scenario with no applicable case is omitted and listed in `run.json.not_applicable`, not BLOCKED. Old-SHA/hash/platform/
backend/agent/model FAIL sign-offs are STALE, never current failures. **Required and optional rows
(§6, §13 D10):**
every manual row is required except macOS, which PPMA marks optional. A missing, stale or `FAIL`
sign-off on an optional row is reported and triaged, never a scenario FAIL or BLOCKED.

**The run verdict is separate:** run-cap exhaustion is **FAIL (cap)** ahead of any scenario
BLOCKED; otherwise any FAIL scenario makes the run FAIL, then any BLOCKED scenario makes it
BLOCKED, and only all applicable PASS scenarios make it PASS. A cap-skipped case may leave its
scenario BLOCKED without relabeling unrelated PASS scenarios as FAIL (cap). Missing evidence
never counts as PASS.

**Required edge-case regression matrix** for #1285's offline runner and #1284's run-level tests
(this proposed document does not claim those executable tests already exist):

| Input | Expected evidence and verdict |
|---|---|
| One case mismatches the row; sibling applies | mismatched case omitted from vote; case-keyed `not_applicable` entry; scenario still evaluated |
| No case applies in a scenario | one scenario-only `not_applicable` entry, no redundant case entries; scenario omitted |
| Cap cannot admit a counted case | `NOT_RUN (cap)`; its scenario BLOCKED absent independent failure; **run FAIL (cap)**; unrelated PASS scenarios stay PASS |
| Manual PASS / current FAIL / missing or stale sign-off | counted case PASS / FAIL / BLOCKED respectively; never `NOT_RUN (manual)` |
| Probation or unexpired-quarantine manual case has FAIL or no sign-off | not counted; does not FAIL or BLOCK the scenario; counted siblings decide the vote |
| Silent user expects N = 0, no question appears | exact unfiltered pending count 0; `no_open_asks` PASS with no waiver or title selector |
| Silent user expects N > 0; regexes overlap or an extra question appears | runtime disjointness/coverage or total-count check fails; no automatic waiver |
| Silent user expects two questions matched by one specific title-group selector with count 2 | offline count sum is 2; runtime passes only if both actual questions match that selector and no extra question exists |
| Pinned reservoir index issue was closed | weekly writer reopens it before updating or fails visibly if denied |

### 9.1 Repeats

Deterministic cases require every planned repeat to pass. For a stochastic case, equivalent
repeats form one vote: the case passes when the majority of its repeats pass. Their
medians feed the metrics. Three repeats of one case never count as three cases.

### 9.2 Triage

Every scenario that fails a weekly or biweekly vote, and every nightly failure, gets a triage
record from a person who read the transcripts. Write **one record per failing case** under
`cases/<case>/triage.yaml`, including a `case` field; for an infrastructure failure with no
attributable case, write a scenario-level `triage.yaml` with `case: null`. These files have their
own schema, are optional and are never part of `case_hash` (§5.4):

```yaml
# cases/<case>/triage.yaml
- {run: <run id>, case: <case-id>, verdict: product_broke, issue: 1301}
# scenario-level triage.yaml, for failures not attributable to one case
- {run: <run id>, case: null, verdict: infra, issue: 1302}
```

Allowed verdicts: `product_broke | model_worse | script_too_narrow | infra`.

`script_too_narrow` leads to widening the case's predicates in a PR, never to a rerun until
green.

## 10. Case lifecycle

```
probation ──one green weekly──▶ active ──flaky──▶ quarantined ──fixed / until passes──▶ active
    │                             │                                     
    └──────────────────────────────┴────────────────▶ retired (reason, ID kept)
```

- **bootstrap:** the initial seed floor cases are reviewed together, manually run once with
  recorded evidence, and committed as `active` so the **first nightly and weekly can PASS**.
  Only later cases start in `probation`.
- **probation:** a new case, or an edit that changes `case_hash` beyond `title`, starts here. It
  runs in the weekly but does not count. After one weekly in which it passed, the weekly workflow
  opens a PR flipping it to `active` (one PR per run, listing every promoted case).
- **quarantined:** needs `owner`, `since`, `until` (≤ 14 days after `since`) and `reason`. Runs,
  does not count. After `until` the runner treats it as `active` without anyone editing the file;
  the status may be set back to `active` in any later PR. Renewing sets a new `since`, `until` and
  reason in a PR.
- **retired:** needs `retired_reason`. Retiring the last active case at a scenario's `floor` tier
  fails `check`; retire the scenario or lower its floor with a reason instead.

## 11. Adding, changing, gating

### 11.1 Offline checks (`python -m tests.scenarios check`, in `make check`)

No model calls, no network (invariant 12):

1. Every `scenario.yaml` and `case.yaml`/`case.md` parses and validates (Pydantic models in
   `schema.py`); unknown keys are errors.
2. IDs are unique, match their directory names, and follow the slug rule.
3. Every referenced fixture and snapshot exists.
4. **Floor:** every non-retired scenario has a non-retired case (`active`, `probation` or
   `quarantined`) that meets its `floor`:
   - `floor: nightly | weekly | biweekly` is met by an automated case whose tier is at or below
     it (`nightly < weekly < biweekly`), so a nightly case meets a weekly floor. A `biweekly` floor
     is also met by a manual case, since manual sign-offs are collected at the biweekly.
   - `floor: manual` is met **only** by a non-retired manual case: an automated sibling never
     stands in for human coverage, so the last manual case of such a scenario cannot be retired,
     and a retired `case.md` stops counting. A floor-meeting manual case must name at least one
     **required** row (§6, D10): an optional row such as a macOS-only checklist never stands in
     for coverage, so such a case cannot meet a floor alone. Offline the check fails a
     `manual`-floor scenario that offers only automated cases, and names them (#1506 F4); it loads
     `case.md` cases, applies the required-row rule, and does not run them (#1291).

    A floor-meeting case must apply to a **platform/backend row run by that cadence** (§1, §15):
    - For `nightly` and `weekly` floors, match the pinned Linux + `openai-compat` row (or use
      `backends: [any]`), **or** the deterministic Linux + `fake` row that the separate fake
      nightly job runs (§13 D7, §15): a case whose only backend is `fake` and whose platforms
      include `linux` meets a nightly or weekly floor. A Windows-only or other-backend case cannot
      meet those floors.
    - For `biweekly` and `manual` floors, match **at least one supported biweekly matrix row**;
      the nightly Linux row is not required. Each applicable **required** platform/backend row
      listed by a counted manual case still needs its own current sign-off (§6, §9; an optional
      row, D10, is recorded but never blocks).
    A floor met only by probation or quarantined cases is valid: applicable runs report the
    scenario `BLOCKED` until a case counts. Once `activated_at` is 14 days old, require at
    least three non-retired cases (#1286); a non-retired `case.md` checklist is one of them,
    even when all its rows are optional and it therefore cannot meet a floor (#1291). Reject
    future `activated_at` dates; do not infer activation from git history.
5. Sibling cases do not share `case_hash`.
6. `quarantine.until` is **on or after** `quarantine.since` and at most 14 days after it;
   `since` is not in the future. A past `until` is valid (§10: the case counts again); the check only prints a notice
   that the status can go back to `active`.
7. **Nightly budget:** for each non-retired `nightly` case **whose scenario is also not retired**
   let `r` be its **effective** repeat count: `3` only for a case validly bound to the reviewed
   `short-task-performance-pack`, otherwise `1` (§17.3), and let `budget.calls`/`budget.minutes`
   be its per-attempt budget. Sum `(r + 1) * budget.calls` and `(r + 1) * budget.minutes` over
   those cases: `r` controlled attempts plus **one** soft-retry reserve per **case**, not per
   repeat (§7.2). An ordinary `r = 1` case reserves 2x its per-attempt budget; a valid
   three-repeat pack case reserves 4x. Both sums must be at most `NIGHTLY_CALL_BUDGET` and
   `NIGHTLY_MINUTE_BUDGET` (constants in `schema.py`; 300 calls and 45 minutes from the first
   measured weeks, §13 D5 — the minute cap moved to 60 by owner decision 2026-11-06, §17.3),
   and they include the performance pack and every remaining nightly anchor. The nightly passes
   `--max-calls NIGHTLY_CALL_BUDGET`, so the run's hard combined cap and the checked budget are the
   same 300-call/60-minute cap; the reserve is inside it, not additional. A pack whose repeats and
   retry reserve leave another nightly case unreserved is not admitted; reduce or move the pack,
   never raise the cap or drop an anchor. A repeat that needed a retry, and any retried attempt,
   cannot seed or confirm a qualified cohort. Repeat-aware admission: the offline validator
   implements it — #2039's `load_reservoir` reserves `(effective r + 1) × budget` per nightly
   case, with `r = 3` for a validly bound pack case and 1 otherwise, so `check` rejects a pack
   that does not fit before any run is selected. The remaining #2039/#2054 runtime work is the
   live lane's spend enforcement against that reserve, not the admission arithmetic. **Fake-profile cases**
   (every listed backend is `fake`, §13 D7) are left out
   of both live sums: they run in a separate nightly job, and `(effective r + 1) *
   budget.minutes` summed over the non-retired **nightly-tier** fake-only cases (in non-retired
   scenarios) is at most `NIGHTLY_FAKE_MINUTE_BUDGET` (140 since 2026-11-04, #2045 + #2043; was 45, in `schema.py`). Weekly- and
   biweekly-tier fake cases are not summed; their jobs are bounded by their own timeouts (#1487).
8. **Expected failures:** validate each `expect_failures[].predicate` as a zero-based index into
   `predicates` that positively asserts the named failure on its actual source; reject unrelated
   or non-positive predicates. For `setup.inbox_user: silent`, require an unfiltered
   `feed: {kind: question, status: pending, count: N}` assertion with an **exact non-negative
   integer** total of pending questions. When `N > 0`, add specific expected-title selectors
   (`kind: question, status: pending, text: "~<expected-title-regex>"`) with exact positive integer
   counts covering every expected question; one selector may cover a group with count > 1;
   when `N = 0`, no title selectors are required and `no_open_asks` passes without a waiver.
   **Offline**, validate source/selector shape, exact non-negative total, exact positive title-group
   counts when `N > 0`, the declared selector-count sum `= N`, and reject identical duplicate
   selectors; semantic regex overlap cannot be proved without Feed data. **At runtime**,
   require actual selector matches to be disjoint, cover all pending questions and sum to `N`, using
   `/_local/feed` items (`kind: question`, `status: pending`, question text in `title`).
   An unexpected extra or missing question fails. Reject vague `>=1` totals.
9. **Dry run** of every case changed in the PR (against `origin/main`), on the fake profile: setup
   restores, apps register, every step is accepted by the server, predicates and invariants
   evaluate without raising. Its verdict is ignored: it proves the harness, not behaviour.

### 11.2 PR gate (hygiene, offline; #1292)

`scripts/ci_hygiene.py` gains a `scenarios` rule, reading the PR body, its linked issues' labels
and its changed paths:

| PR | Must |
|---|---|
| `Closes #n`, #n labelled `type/feature` | change something under `tests/scenarios/` and declare `Use cases: added ...` or `Use cases: updated ...`; `Use cases: not needed, because <reason>` requires a maintainer's approving review |
| `Part of #n` for a feature | declare `Use cases: ...`; only the closing PR must deliver a case |
| `type/bug`, `type/perf`, others | declare exactly one `Use cases: added ...`, `Use cases: updated ...`, or `Use cases: not needed, because ...` (declaration only) |
| retires a case | the case has `retired_reason` (also checked by §11.1) |

The PR template (`.github/pull_request_template.md`) uses the one declaration token:

```markdown
- [ ] Use cases declaration completed (exactly one of the three forms below; see `docs/specs/regression-scenarios.md` §11.2).

<!-- Replace TODO with exactly one of:
     added <scenario/case>, updated <scenario/case>,
     or not needed, because <concrete reason>.
     TODO is intentionally invalid until edited. -->
Use cases: TODO
```

Every PR declares **exactly one** `Use cases:` line; the template, standard (§11.3) and
implementation use that same token. The template's default `Use cases: TODO` is deliberately
invalid until replaced; blank reasons, angle-bracket placeholders and boilerplate reasons do
not count as a completed declaration (warn in report-only mode; fail in enforcing mode). All
declaration and feature rules begin in **report-only** mode (`::warning::`) until #1292 switches
them to failing. D2 (owner, 2026-10-26) decided only that the feature rule may be escaped with a
maintainer's approving review; it did not switch the mode. **The reservoir-index issue protection
is a hard failure from day one**, never report-only; its issue is reopened if closed (§11.4).

### 11.3 How a developer adds a case

1. Pick the scenario whose `goal` the case proves, or create a scenario for the feature (one
   scenario per feature; family from §12).
2. Copy a sibling case directory, change `id`, `differs_by`, `steps`, `predicates`; commit
   fixtures next to it.
3. `make check` (schema, budget, dry run).
4. Optionally run it live: `make scenarios TIER=weekly SCENARIOS_ARGS="--case <scenario>/<case>"`.
5. Open the PR. The case starts in `probation` and counts after its first green weekly.

### 11.4 The reservoir index

`python -m tests.scenarios index` renders every scenario and case (ID, title, tier, status,
platforms, last verdict from the newest weekly `run.json` if given) as Markdown. The weekly
workflow writes it into the body of the protected **Issue #1370**, labelled `type/test` and
`area/ci`. The repo is the source of truth; nobody edits the issue body. When the weekly index
writer is implemented and enabled, it **must** read the pinned issue state before publishing;
if closed (even by a direct/manual action), it reopens the issue using `issues: write` **before**
updating the generated body. If reopening or updating fails, the sync fails visibly instead of
claiming the index is current. Independently, `ci_hygiene.py`'s `scenarios` rule must hard-fail
PRs that would close it from the day that protection is enabled. These are rollout requirements,
not claims that this docs-only PR enables the workflow or gate.

## 12. Families and seed scenarios

Each family starts with at least one scenario seeded from what already runs. Before the first
nightly, reviewers manually run and record the initial floor cases and mark those seeds `active`
(§10); **the first nightly/weekly is expected to PASS if those cases pass**, not BLOCKED due to
all cases being in probation:

| Family | Seed scenario | Seeded from | Floor |
|---|---|---|---|
| `core` | `core-confidence`; `core-event-integrity` (#2047: duplicate id recorded once, out-of-order events keep their `occurred_at`, contradictory app facts both preserved — weekly fake-row rehearsals); `core-request-answered` is planned, not yet seeded (cases proposed in `docs/plans/2026-10-26-scenario-catalogue.md` §3.4) | `tests/live/test_live.py` flows | nightly (`core-event-integrity`: weekly, #2047 weekly edge coverage) |
| `apps` | `apps-sender-receiver-roundtrip` (sender-only, receiver-only, both) | soak stand-in apps | nightly |
| `history` | `history-import-then-operate` | the soak's import + three parallel operations | nightly |
| `backends` | `backends-same-answer` on openai-compat and jiuwenswarm | the soak's agent options | nightly on one pinned backend; all at biweekly |
| `missions` | `missions-dispatch-kinds` (investigation, execution, cron, custom trigger; stop; postpone) | `tests/live` dispatch tests | weekly |
| `install` | `install-clean`, `install-upgrade` | an automated weekly case on Linux from `scripts/ci_upgrade.py` (`install-clean/linux-stable`: the stable tag the Weekly pre-fetches, through its own `install.sh`, #1785; `linux-upgrade`/`linux-rollback`: the populated candidate upgrade and checkpoint rollback drill, #2049), plus a manual `case.md` per platform (`windows-stable-manual`: the Windows installer's channel, checksum, startup, saved model, restart and uninstall, where the automated `windows-stable` row is retired in place because no lane passes a Windows platform; it starts in `probation` like every new case (§10) and becomes a `counted` manual row on its first PASS sign-off, because D10 makes the Windows row required, #2208) | weekly (floor_reason: platforms) |
| `gui` | `gui-controls` | `/app/` headless-browser seeds (#1293): the nightly request-box core and the weekly settings controls are probation/automated on Linux fake. `nightly.yml`'s `gui-fake` job calls `gui-report.yml` (`soft_fail: true`) and that workflow runs `tests.scenarios run --tier weekly --gui`, so both cases are selected (EN/ZH, zero calls, CN tier-1 pool); the lane is advisory and consumes per-attempt observations only (§15). The cadence fake jobs never pass `--gui`, so they never select a `ui: web` case and the nightly tier cannot red them (§7.1). Run 40377307929 executed both cases at 4604498b and predates the tier/goal change, which alters `case_hash`, so a run on the merged SHA is the current receipt. A live-model configure → Test → feed-answer main path is **not yet** established; Electron and native windows manual | weekly (the coverage floor; selection is `--tier weekly`; probation, promotion pending) |
| `linking` | `linking-native-app` | `tests/native_app`, `make conformance-linking` | weekly |
| `runtime` | `runtime-engine-outage`, `runtime-delivery-recovery`, `runtime-restart` | `tests/api/test_engine_outage_recovery.py`, `test_restart.py`, `test_replay_scenario_158.py` (#2044: a graceful stop/start and a clean SIGKILL keep accepted state with no extra startup inference or duplicate effect; a cassette replays the same domain flow with every live-engine constructor trapped) | nightly (fake row, zero calls; probation, promotion pending #1283; #2044's nightly anchors — the budget cap that blocked that was raised to 120 by #2045) |
| `data` | `data-backup-restore` | `tests/storage/adapters/test_backup.py`, `tests/bootstrap/test_budget_backup_recovery.py` (#2044: an online backup restores into an empty directory and the service continues; corrupt/newer/non-empty/empty-root restores refuse without damage; monetary obligations survive restart and restore) | nightly (fake row, zero calls; #2044's nightly anchors since #2045 raised the fake-row budget cap to 120) |

A backend row executes only when the lane's pinned `SOAK_AGENT` is that backend: both live lanes
map `jiuwenswarm` to `--backend jiuwenswarm`, so `backends-same-answer/jiuwenswarm-request` runs on
the first night or week the owner pins that row, and until then it is a documented row no scheduled
lane selects (#2208). Covering every backend therefore needs one run per pinned backend, not a code
change.

The soak's two phases move into `history-import-then-operate`; once that scenario has been green
in the nightly for a week, `make soak` becomes `make scenarios TIER=nightly` and `tests/soak/`
keeps only the shared driver, checks and metrics.

`schema.FAMILIES` accepts four further families that have no seed scenario yet, because the
catalogue (`docs/plans/2026-10-26-scenario-catalogue.md` §3) plans them: `desktop` (§3.2,
manual on Windows first, D10), `contract` (§3.3), `data` (§3.9) and `trace`
(§3.10). A family is valid before its first seed so a new scenario can be added without a
schema change; seeding one is §11.1's coverage check, not this table (#1506 F6).

## 13. Owner decisions (#1283)

Decided by the owner on 2026-10-26 (#1476):

| | Decision | Decided |
|---|---|---|
| D1 | Manual cases: separate required sign-off, or votes? | separate required sign-off (§9) |
| D2 | Feature gate escape hatch: allowed with maintainer approval, or none? | allowed with a maintainer's approving review; the rule may leave report-only mode (#1292) |
| D3 | Probation length | one green weekly |
| D4 | Weekly/biweekly bar (superseded 2026-10-29, #2038) | §17: every required capability and deterministic edge passes; majority only within equivalent stochastic repeats/variants; ordinary non-required stochastic cases are diagnostic on both weekly and biweekly; weekly also proves recovery and calibrated metrics |
| D5 | Nightly budget | 300 calls, 45 minutes for live cases from the first measured weeks; the minute cap moved 45 → 60 by owner decision 2026-11-06 (#2061, the pack, §17.3) |
| D6 | Quarantine | owner + ≤ 14 days; once expired the case counts again like an active one (its failure fails the scenario); failed votes get a triage record |
| D7 | Fake-profile cases | their own parallel nightly job and minute cap, outside the live budget (§11.1) |
| D8 | Weekly repeats and spend | 3 repeats per case, on the shared gateway key, with a hard `WEEKLY_MAX_CALLS` cap (start 1,500); a provider `budget_exceeded` is BLOCKED (infra), never PASS |
| D9 | Default hard invariants | the twelve in §8.1 join `default`, report-only for the first week |
| D10 | Desktop and installer platform | **Windows first.** Desktop, installer and upgrade checks are manual `case.md` checklists signed off by an assigned Windows tester; macOS rows, including macOS-only features such as EventKit, are optional and never block a release. Automation on a Windows runner comes after the Linux cases are green |
| D11 | Cadence day | **Tuesday night** (§15): the weekly runs every Tuesday night; in a release week the biweekly on the candidate replaces it; Wednesday and Thursday are for fixes and sign-off; Friday releases `X.(Y+1).0` or skips |
| D12 | Placement exceptions (amended 2026-10-29) | GUI main path is nightly on fake; §17 requires its product journey for the full cadence claim, authored under M6 #2046, although current wiring is advisory pending #2039/#2046. M4 mechanism acceptance does not depend on that content. Filters and surface-size retain weekly floors with a `floor_reason` |

### 13.1 The promotion matrix

**Approved target:** §17 and Amendment 20 strengthen the rows below. Current scripts still
need #2039–#2055 and #2061; this table does not assert that new gate wiring exists.

One row is read per cadence, for the exact SHA the evidence names. Evidence naming another SHA,
`case_hash`, platform, backend, agent or model is `STALE` and allows nothing. `BLOCKED` and
`NOT_RUN` are never PASS. The version rules are ADR-0021 Amendments 14 and 15, and the release PR
and its `merge-gate` are unchanged (Amendment 4); the cadence policy itself is Amendment 16.

| Cadence | Evidence on the exact SHA | Allows | Refuses, and what happens instead |
|---|---|---|---|
| nightly | PASS: existing proofs plus every required nightly capability (including GUI), hard invariants and required calibrated benchmarks (§17) | the nightly tag `X.Y.(Z+1)` (Amendment 14) | — |
| nightly | FAIL, BLOCKED, NOT_RUN or STALE | nothing | no tag; fix forward or wait for a later night that proves the same SHA; a newer failure is never replaced by an older PASS |
| nightly | an LLM narrative finding | an advisory issue only | never vetoes a tag, checkpoint or release (Amendment 10) |
| weekly | PASS: all required nightly/weekly behaviours and deterministic cases, usable rollback drill and required calibrated benchmarks (§17) | the immutable checkpoint tag `weekly-YYYY-MM-DD`, created only by the post-run observer (§15) | does not authorize a stable release or a nightly tag |
| weekly | a probation case whose own attempt passed on this run's exact SHA and current `case_hash`, whatever the checkpoint's verdict (PASS, FAIL, BLOCKED or NOT_RUN; never STALE) | its promotion PR (one per run, listing every promoted case; §10) | a promotion PR is not a checkpoint: the run's own rows still decide the tag |
| weekly | FAIL (including 0 counted passes), BLOCKED or NOT_RUN | no checkpoint (a current run's promotion PR is still allowed, above) | keep the previous checkpoint; triage the failed vote (D6); a new dispatch is a new run on the same SHA — a green one may create the checkpoint the red run never created — and nothing is ever a relabelled PASS (§15.1) |
| weekly | STALE | nothing — not even a promotion PR | stale evidence names another SHA, `case_hash`, platform, backend, agent or model, so it proves neither the checkpoint nor the case |
| biweekly | PASS for all required behaviours on every required row, calibrated metrics and every required same-SHA manual sign-off (§17, D1, D10) | that week's `weekly-YYYY-MM-DD` checkpoint, and Friday's release PR cutting `X.(Y+1).0`; the PR merges behind `merge-gate` and `ppma-vX.(Y+1).0` follows its head (Amendment 4) | — |
| biweekly | any required row FAIL, or a failing manual sign-off | nothing | skip the release, or fix on a new SHA that is proved again; never promote an unverified checkpoint |
| biweekly | BLOCKED: a required runner, backend or judge is unavailable, or a required manual sign-off is missing (absent, not failing and not stale) | nothing | no release that Friday; missing infrastructure or a missing sign-off is never a PASS (§9; Amendment 16 point 4) |
| biweekly | STALE: a row or sign-off for another SHA, `case_hash`, platform, backend, agent or model | nothing | the stale evidence counts as missing, not as `NOT_RUN (manual)` |
| any cadence | a counted PASS plus any hard-invariant failure | no tag, checkpoint or release (a probation pass still opens its promotion PR, above) | the hard invariant fails the run whatever the vote or the judge says (§8.1); no probabilistic vote overrides it |
| any cadence, optional macOS row | FAIL, BLOCKED or STALE | nothing | reported and triaged; never blocks a release, including a macOS-only feature case such as EventKit (D10) |

`NOT_RUN (cap)` fails only the tier whose budget it exhausted (D5, D8); a provider
`budget_exceeded` is BLOCKED (infrastructure), never PASS. Current #1287 per-task comparisons remain implementation-advisory pending #2052–#2054.
The accepted policy is now §17: calibrated required bounds decide every cadence assurance.
The separate #1557 physical-ask soak guard is retained; a green legacy result is not full cadence proof. The offline negative cases live with the state machine: `tests/ci/test_ci_cadence.py`
and `tests/ci/test_ci_cadence_actions.py` cover stale evidence, a green nightly after the cutoff,
a failing or stale manual stamp, a missing required row and a failed row; the runner's budget
refusal is in `tests/scenarios/test_runner.py`, and hard-invariant precedence over a vote and a
stale pin is in `tests/scenarios/test_vote.py`. Judge-vote and performance negatives arrive with
#1286 and #1287. None of this enables a tag: `scripts/ci_cadence.py` stays report-only until #1284
wires it in (§16).

## 14. Data and privacy

Fixtures and snapshots are synthetic: no real person's mail, health data, calendar or photos.
Pictures are made for the purpose or from licence-free sources noted in the fixture's directory
`SOURCES.md`. A cassette is published as an artifact only when its header marks it synthetic
(#463, as the nightly does today). Manual-run recordings stay on the tester's machine unless the
case's data is synthetic.

## 15. Current workflow implementation and remaining wiring

The implementation notes below retain their actual/legacy proof boundaries. §17 and Amendment
20 define the stronger accepted target; weak counting or advisory-only GUI/metric behaviour
described here cannot establish full cadence assurance. No workflow is changed by this doc update.

- `nightly.yml`: the `soak` job calls `make scenarios TIER=nightly` once §12's migration is done;
  until then both run. Same runner, agent, model and cap variables (`SOAK_*`). It runs live
  cases only: `--backend openai-compat`, call cap `NIGHTLY_CALL_BUDGET`.
- **A `fake` job in every cadence** (new, §13 D7): `nightly.yml`, `weekly.yml` and
  `biweekly.yml` each run, in parallel with their live job and on the same SHA,
  `python -m tests.scenarios run --tier <that cadence> --platform linux --backend fake --agent fake`.
  No call cap is needed (the fake agent makes no model calls). The nightly's wall time is bounded
  by `NIGHTLY_FAKE_MINUTE_BUDGET`, and the weekly and biweekly by their own job timeout. These
  are the only cadence fake jobs that run `backends: [fake]` cases, and the live jobs never
  select them (§7.1). Each fake job's verdict is part of its cadence's: a red fake job is a red
  nightly (no patch tag), a red weekly (no rollback tag) or a red biweekly row.
- **PR CI executes the deterministic half of the reservoir** (`scenarios.yml`'s `scenarios-fake`,
  #2202): every non-draft PR runs `python -m tests.scenarios run --tier biweekly --agent fake
  --agent-model fake --backend fake --platform linux --max-calls 0` and uploads its
  `scenario-execution.json`. A broken setup, step or predicate then fails the PR that wrote it
  instead of the next night's or week's fake lane. Every applicable fake-only case runs (the
  `ui: web` ones still need `--gui`), not only the cases the diff touches: a changed product path
  can break a case the PR never edited, and the row makes no model call and no network call (§1,
  invariant 12). The job is **advisory** — not in
  `REQUIRED_CHECKS` — until it has run green on real PRs; §11.1's offline checks stay the only
  scenario obligation a PR must satisfy. It owns a workflow of its own rather than sitting in
  `ci.yml`: gate-queue fails `merge-gate` on a watched workflow that ends without success, so a
  red case inside `CI` would block an unrelated PR and delay the gate until the job finished.
- **The GUI fake lane is separate from those fake jobs** (#1293 D7): `nightly.yml`'s `gui-fake`
  job calls `gui-report.yml` with `soft_fail: true`, and that workflow runs
  `python -m tests.scenarios run --tier weekly --backend fake --agent fake --agent-model fake
  --gui`. It selects at `--tier weekly`, not at the cadence tier, so both GUI cases are selected
  on every night, and `--gui` is what admits `ui: web` cases at all (§7.1): the cadence fake jobs
  never pass it, so they cannot select a case whose Chromium they do not install. The job is
  advisory — absent from `report` and every tag's needs — and it consumes only
  `scenario-execution.json`, whose per-attempt observations carry no scenario vote; §7.3's
  `run.json` with `verdict`/`vote` belongs to the future runner the cadence will use. Neither
  §9's BLOCKED rule nor the red-fake-job rule above reaches this lane.
- `weekly.yml` (new, #1284; today's `cadence-evidence.yml` moves here): **every Tuesday night**,
  after that night's nightly, on the latest green nightly SHA, `TIER=weekly`, call cap
  `WEEKLY_MAX_CALLS`; writes the reservoir index; opens the probation-promotion PR; on green, tags
  the SHA as the weekly rollback point (§13 D11).
- **The Weekly checkpoint is written by a post-run observer, not by the lane**
  (`.github/workflows/weekly-checkpoint.yml`, #1284): a `workflow_run` job on `main` that
  re-authenticates the finished run's required jobs, steps and three artifact ZIPs, re-verifies
  the proven Nightly through the API (exact SHA, `main` ancestry, `check`/soak/live), and only
  then creates `weekly-YYYY-MM-DD` once (`scripts/ci_cadence_checkpoint.py`,
  `scripts/ci_cadence_refs.py`). A step inside the lane cannot authenticate its own
  not-yet-uploaded artifacts, and the lane executes the candidate tree, so neither may hold the
  write. The tag date is the run's own UTC creation day, never a caller's choice; an existing tag
  naming another SHA is reported and left alone, and a rerun at the proof boundary is `BLOCKED`
  (§15.1). Its step map is the proof's own evidence, and the legacy D4 aggregate is enforced
  there: every scenario row must carry its counted flag, and at least one counted (active,
  non-probation) case must have observed a pass; a probation-only lane runs but can never create
  a checkpoint. The accepted §17 required bar supersedes that aggregate. The
  Nightly is re-authenticated by run **and** attempt, and both are bound into the proof-manifest
  digest. It freezes no candidate, publishes no release and writes no gate status.
- **The release-week candidate is frozen by a second post-run observer**
  (`.github/workflows/biweekly-candidate.yml`, #1284): on a completed `cadence-evidence.yml` run it
  reads only that run and attempt's `candidate-inputs-*` receipt, requires all seven pinned inputs
  (fixtures, scenarios, dependencies, backend, model, judge and the test-specification revision),
  re-authenticates the Nightly through the API (exact SHA, `main` ancestry, `check`/soak/live), and
  only then creates the annotated `biweekly-candidate-YYYY-MM-DD` once
  (`scripts/ci_cadence_candidate_freeze.py`, `scripts/ci_cadence_refs.py`). The tag message *is*
  the canonical manifest, so the candidate SHA, cutoff and pins are readable from the ref alone and
  a later `main` merge cannot alter them. A Weekly Tuesday, a manual dispatch, a receipt of another
  attempt, a conflicting existing tag and a non-green Nightly all write nothing; a Weekly Tuesday
  reports `SKIPPED` and stays green. It publishes no release and writes no gate status.
- `biweekly.yml` (new, #1284, #1288): on the cutoff Tuesday night, on that day's green nightly SHA
  (the frozen candidate), `TIER=biweekly` on each automated platform/backend row. It replaces that
  week's weekly and, when green, also tags the rollback point; because it stands in for the
  weekly, it **also writes the reservoir index (§11.4) and opens that week's probation-promotion
  PR** (§10), so a release week does not skip them. The Windows tester's sign-offs on
  the same SHA are collected Wednesday and Thursday; Thursday stamps the candidate; Friday's
  release PR cuts `X.(Y+1).0` from it or the release is skipped.
- Every run uploads its results directory as an artifact (30 days), as the nightly does today
  (#900).

### 15.1 Reruns, fix-forward and idempotency

A cadence run is identified by its cadence, its exact SHA and its `run_id`; a piece of evidence
additionally names its `run_attempt`. What counts as `STALE` evidence stays as §13.1 defines it; a
different run on the same SHA is not stale evidence, it is a different run, and the rules below say
what it may add.

- **A redelivered event is a no-op**: a duplicate delivery of the same `run_id` and `run_attempt`
  re-posts that attempt's verdict and adds nothing. It can never turn a red night green, and it
  never moves, renames or deletes a tag.
- **A rerun is the same run again**: a rerun of an existing run (a new `run_attempt` of the same
  `run_id`) re-reads every attempt of that run, each job's newest, so "Re-run failed jobs" on a
  soak, live or tag job keeps the other jobs' proof and lets the newest attempt decide
  (`scripts/ci_nightly_tag.py`, #1316). The newest attempt decides only attempt-scoped results: a
  hard-invariant failure in any attempt of the run is never cleared by a rerun (§7.2, §8.1,
  §13.1), so that run stays FAIL and creates no tag or checkpoint. A run that is green as a whole
  may then create the one tag or checkpoint its proof allows; a rerun never creates a second one and
  never moves, renames or deletes the one that exists.
- **A new dispatch is a new run**: a manual dispatch of the same cadence on the same SHA gets its
  own `run_id` and executes again. When it is green it may create the tag or checkpoint the earlier
  red run never created, and it never relabels that earlier run. This is the fix-forward path on
  the same SHA.
- **A run that changed mid-verification is BLOCKED**: an attempt whose state or artifacts changed
  while they were being verified proves nothing, whatever a later read says.
- **Tags and checkpoints are create-only**: the nightly tag and the weekly `weekly-YYYY-MM-DD`
  rollback tag are created once (`POST /git/refs`) and never moved or deleted. A later red attempt
  of a run whose tag already exists cannot revoke it — creating a checkpoint is never a `PATCH` or
  a `DELETE` — and the red night raises the failure alarm instead (#1304). The weekly never treats
  the tag alone as proof: it selects the SHA whose full-run artifacts it authenticated, so an
  existing tag can never make a red night a candidate. An ambiguous POST is re-read before any
  second write (`scripts/ci_nightly_tag.py`, `scripts/ci_cadence_refs.py`).
- **A tag-name collision is reported, not silently skipped**: when a green night's version name
  already exists on another commit, the name keeps pointing at the older SHA and the newer night is
  reported as untagged with a warning; the older SHA is never re-pointed and the newer one is never
  treated as recorded.
- **Out-of-order completion cannot regress the pointer**: the latest-pass pointer only moves
  forward, so an older or lower run finishing last never overwrites a newer value, and the pointer
  authorizes nothing by itself (`scripts/ci_cadence_pointer.py`).
- **Fix forward, never relabel**: a red nightly or weekly is fixed by a later green run on the same
  SHA or on a new SHA. An older PASS never replaces a newer FAIL, a red run's evidence is never
  edited into a green one, and an existing checkpoint or tag is never rewritten — the later green
  run creates the next one. A failed vote is triaged (D6), not recast.
- **No bypass**: a cadence workflow never runs PR code, never holds a live secret in a PR context,
  and never writes a gate status. Promotion stays the release PR and its `merge-gate` (#527,
  Amendment 4); no cadence lane merges, tags a stable release or selects a candidate on its own.

`tests/ci/test_ci_cadence.py`, `test_ci_cadence_refs.py` and `test_ci_cadence_pointer.py` cover the
offline negatives: a hidden red run, a duplicate or out-of-order write, an annotated or existing
tag, and a lower pointer value after a higher one. None of these rules enables a tag by itself:
`scripts/ci_cadence.py` stays report-only until #1284 wires a fully proved Weekly PASS in.

## 16. Original rollout order (historical; current delivery order is §17.4)

1. `schema.py`, `check`, the dry run and their offline tests; seed reviewed and manually
   exercised initial floor cases as `active`, later additions as `probation` (#1285).
2. The runner (`run`, steps, predicates, invariants) sharing the soak's driver and checks (#1285).
3. Repeats, votes, judge (#1286); metrics written per attempt (#1287).
4. The hygiene rule in report-only mode, the PR template line (#1292), the reservoir index (#1285).
   Manual cases and `distill` (#1291); the `gui:` step and GUI seeds (#1293).
5. `weekly.yml`, promotion PRs, rollback tags (#1284).
6. Biweekly rows and sign-offs (#1288): the report-only `release-matrix-v1` manifest and its
   offline validator exist (`docs/specs/release-matrix.md`); wiring a lane to it, tag or release
   permissions is still pending.
7. Soak migration (§12).

## 17. Cadence coverage and performance acceptance (owner accepted 2026-10-29, #2038)

ADR-0021 Amendment 20 supersedes D4's aggregate pass bars and the rolling-baseline acceptance
policy. Standard §3.0 and §4.1 are normative. This is an approved implementation target, not a
claim that current scripts enforce it. M4 mechanism issues #2039/#2040/#2052–#2054 and M6 content issues
#2041–#2051/#2055/#2061 deliver it; the catalogue §8 maps the
actual work. Existing workflows, version semantics, trusted-main execution, merge-gate and the
Core's authority remain unchanged by this documentation update.

### 17.1 Capability obligations and required results

Create `tests/scenarios/coverage.yaml` through #2039. It independently records stable capability
IDs, minimum cadence, required rows, case IDs/current hashes or exact in-suite selectors,
evidence kind (fake product path, real inference, real provider, native/manual), result assertions
and named required metrics. Its revision joins the freeze/proof digest. This file is planned;
do not add unsupported keys to current scenario/case YAML before its schema and runner exist.

Every critical capability has a nightly automated anchor. Existing deterministic pytest and
conformance tests count only with evidence that their exact selectors ran on this SHA; a
`source_tests` link is insufficient. One useful live anchor complements exact fake grids.
Predicates assert the requested result, arguments, causal provenance and appropriate negative
effects. Any-event/any-decision counts alone cannot prove an answer, effect, import or recovery.

Required capability/edge obligations are evaluated independently of lifecycle/voting. Their
only case becoming probation/quarantined/retired, not applicable, cap-skipped or unexecutable
leaves the obligation unproved unless a reviewed replacement covers it. No bootstrap promotion
to `active` without the normal case evidence is authorized. Known required deterministic
failures fail the cadence, including failures of required cases otherwise excluded by lifecycle.
Missing/stale/incomplete evidence blocks it. A hard failure always outranks a soft majority.
2/3 voting may decide equivalent stochastic repeats/variants of one behaviour; it cannot allow
one functional capability or independent required edge to compensate for another. An ordinary
non-required stochastic case is outside this required bar: its §9.1 case verdict is reported and
triaged, but it neither sets nor blocks the weekly or biweekly required result (a hard-invariant
failure still fails the run).

Required evidence must carry all inputs needed by its invariants. An entrypoint's boolean,
missing state/policy, empty ledger, absent provider usage or simulated native display cannot
establish a trusted PASS. Unimplemented product behaviour is BLOCKED and stays visible.

### 17.2 Meaning of each cadence

| Cadence | Required evidence before the full cadence claim/promotion |
|---|---|
| Nightly | Existing check/soak/live/Missions proofs, every required nightly capability including the GUI product journey, hard invariants and the calibrated short benchmark pack on the pinned main row |
| Weekly | All nightly obligations, every known required weekly edge/recovery case, populated candidate upgrade and usable rollback drill, and calibrated best-reference bounds |
| Biweekly | Weekly obligations plus endurance/load, every required platform/backend row, real-provider and native evidence where claimed, and all required same-SHA manual sign-offs |

Weekly rollback evidence names the binary/version, backup and schema digests, environment/row
and recovery point. Populate memory/settings/credentials/pending work/monetary liabilities in the
previous stable, upgrade to the exact candidate, do useful work, stop it, restore the matching
checkpoint backup into an isolated rollback installation and do useful work again. Old-stable
clean install and record equality alone are insufficient. Never downgrade an incompatible DB
in place; post-backup changes and untested platforms are outside the recovery promise.

D10 stays Windows-required/macOS-optional. Report Mac/EventKit uncertainty explicitly; the green
required matrix grants no Mac assurance. Add the installer/control checklist as a required
Windows matrix row rather than assuming the semester trace covers it. A 90-minute walkthrough
is compressed; a true five-day same-candidate trace needs an earlier freeze or longer window.

### 17.3 Performance reference and budget

Implement the complete standard §4.1 algorithm through #2052–#2054: trusted total-task counters
and durable history; best verified from five three-repeat cohorts plus independent confirmation;
conservative confirmed improvements; immutable provenance and calibrated noise; latest-five
trend as diagnosis only. Positive cost/token/latency bounds are best verified +5%; accuracy is
best verified -5% with required facts and absolute floors. Zero and signed-growth references use
pinned absolute limits. Accepted fluctuations never relax a reference. Missing history/usage is
NO_BASELINE, not PASS, and a changed model/hash/environment needs its own stratum and paired
bridge on the retained workload. The bridge must preserve its inherited performance envelope
across successive configuration changes, not merely equal answer quality. Failed/incomparable
bridges block promotion unless the owner explicitly approves the quantified regression and
replacement bound/scope with old debt retained; a new key cannot turn cost 100 into a 200 best.

Preserve retries/failed calls in total task cost and reliability. Do not add cache counts twice
or present unpriced usage as zero USD. A complete passing cohort is needed to train references;
a majority-correct case with failed repeats cannot seed a best. Cold/warm cache, test-judge
overhead and physical-ask metrics are separate from successful task cost.

**The nightly performance pack is identified, not inferred.** It is exactly the case IDs or exact
in-suite selectors bound to the required capability `short-task-performance-pack` in the reviewed
`tests/scenarios/coverage.yaml` (#2039), authored by #2061. A case is a valid pack case only when
it is `tier: nightly`, applies to the pinned main row, explicitly declares `repeats: 3`, declares
at least one performance metric it feeds, and is not retired. Every valid pack case runs three
repeats; every other nightly case runs one. If the binding is absent, empty, or any bound case
fails any of those criteria (non-nightly, not applicable to the pinned main row, `repeats` not 3,
no declared performance metric, or retired), there is no valid pack: ordinary nightly cases still
run once, but required performance evidence stays NO_BASELINE/BLOCKED and cannot claim a full
performance PASS. An unlisted nightly case never gains the three-repeat exception from measuring a
metric. Ordinary functional anchors keep one attempt plus their allowed soft retry.

**Reservation is repeat- and retry-aware.** For each nightly case let `r` be its effective repeat
count (`3` only for a valid pack case, otherwise `1`) and let `budget.calls`/`budget.minutes` be
its per-attempt budget; reserve `(r + 1) * budget.calls` and `(r + 1) * budget.minutes`. The `r + 1`
covers `r` controlled attempts plus **one** soft-retry reserve per **case**, not per repeat:
2x an ordinary `r = 1` case and 4x a valid three-repeat pack case. The sum across the pack and
every remaining nightly case must fit the same hard 300-call/60-minute combined cap. The single
soft retry applies to the case's functional verdict only under §7.2's predicate/judge rule and is
recorded on the failing repeat; its cost stays in budget/cost accounting, and a case or repeat that
needed a retry cannot seed or confirm a qualified cohort. If the reserve cannot fit, reduce the
pack's repeats/workload or move it to the weekly; never raise the cap or skip a required anchor.
2026-11-06 (#2061): the M4 admission work (#2039) implemented this — the validator identifies the
bound pack and reserves `(r + 1) × budget`, and #2061 populates the binding with the fixed short
answer and its warm sibling at 4×. The minute cap is 60, not 45: with the pack reserved 4×, no
45-minute arrangement held the pack, the retained anchors and the impact selection's shadow pool
(`test_the_checked_in_night_has_something_to_shadow`), so by owner decision 2026-11-06, flagged in
#2061's PR, the cap moved 45 → 60 — the recorded one-time exception to "never raise the cap",
made for the pack.
Weekly retains its 1,500-call cap and three repeats. Tail P95 needs a
declared load sample count, not an estimate from three timings — #2061's sustained-load row
declares 48 requests at concurrency 6 with 24 resource samples. Existing #1557 soak regression
guards remain required while their recent-night comparisons are supplemented by the global
reference.

### 17.4 Rollout and milestone ownership

Report functional, required-coverage, recovery and performance states separately. Legacy green
tags/checkpoints remain immutable historical evidence of the checks they ran. M4 mechanism
acceptance completes when #2039/#2040/#2052–#2054 are implemented and verified; it does not
require authoring the comprehensive M6 scenario pool or running every coverage campaign. Until
both the M4 mechanisms and the required M6 content/campaign evidence exist, the combined result
must not be presented as full cadence assurance. Owner-approved
bootstrap exceptions are explicit, scoped and dated; they cannot claim full performance PASS or
complete M6's coverage campaign. The D9 report-only window through 2026-11-03 is unchanged; its unblocking evidence and
hard enforcement are prerequisites to the full claim, not a waiver of required safety proof.

Delivery order: M4 mechanisms #2039/#2040 establish obligations/execution; M6 content #2041–#2046
covers daily useful work; #2047–#2051 prove weekly known edges/recovery; #2055 completes biweekly
depth; #2061 authors the benchmark workloads/cases. M4 mechanisms #2052/#2053 establish trusted
history and the fixed reference, with #2054 wiring promotion gates over #2061 content. Measurement
and comparator work may proceed alongside the daily anchors without sharing implementation
ownership. The catalogue's issue table supplies exact file targets, dependencies and checks.

### 17.5 Milestone correction (owner, 2026-10-29)

M4 is the mechanism milestone: #2039 coverage admission/aggregation, #2040 executable step and
evidence adapters, #2052 trusted measurements/history, #2053 best-reference comparison and #2054
promotion wiring. Its implementation tests establish those mechanisms and their fail-closed
behaviour. They do not require authoring the comprehensive product scenario pool to close M4.

M6 is content: #2041–#2051 nightly/weekly cases, #2055 biweekly/manual content, and #2061 the
representative benchmark workloads split from #2054. It owns real case inventory, activation
and comprehensive campaign evidence. Required release/matrix integration retains existing
owners such as #1284/#1288. Completing M4 cannot substitute for missing M6 evidence when making
a full nightly/rollback/release assurance. No implementation issue was claimed by this doc task.
