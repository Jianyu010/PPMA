# Release cadence and regression testing standard

A portable standard for nightly, weekly and biweekly quality runs, scenario-based regression cases,
and stable releases. Version 1.1, 2026-10-29 (coverage and non-drifting performance amendment).

This file is product-neutral, so other repositories can adopt it unchanged. PPMA's application of
it is `docs/specs/regression-scenarios.md`: that spec names PPMA's routes, checks and issues. Where
the two differ, this standard sets the rules and the spec records PPMA's choices within them.

> **The standard in one paragraph.** Three nested cadences decide what a build is worth.
> Nightly proves daily usefulness, weekly proves a usable rollback point, and biweekly adds
> platform/backend depth and human sign-off for stable release. Scenarios hold genuinely
> different cases, executed by reviewed adapters. Required capabilities and deterministic
> safety/recovery cases must all pass; voting applies only within equivalent stochastic
> variants of one behaviour. Each critical capability has a daily anchor, and missing evidence
> cannot grant PASS. Performance is bounded by the best verified historical reference, with
> recent trends retained for diagnosis. A feature-closing PR leaves regression coverage behind.

## How to read this document

Sections 1 to 4 are policy: versions, cadences, pass bars and what to test. Sections 5 to 11 are
the build specification: file formats, the runner, verdicts, lifecycle and gates, detailed enough
to implement without further discussion. Section 12 says how to port the standard to a repository
and what that repository must provide. Section 13 lists every tunable with its default. Words in
**bold** in a rule are normative. A repository may tune the numbers (section 13) but not the
rules.

| Section | Covers |
|---|---|
| [1. Terms](#1-terms) | scenario, case, repeat, tier, invariant, predicate, verdicts |
| [2. Versions and build identities](#2-versions-and-build-identities) | dev builds, tags, what each cadence does to a build |
| [3. The three cadences](#3-the-three-cadences) | nightly, weekly, biweekly; the two-week cycle; failure handling |
| [4. Pass bars and metrics](#4-pass-bars-and-metrics) | failures, tokens, latency, accuracy, resources; baselines |
| [5. What to test](#5-what-to-test) | test families every product should consider |
| [6. Scenarios and cases](#6-scenarios-and-cases) | the model, tiers, human-run cases, repository layout |
| [7. File formats](#7-file-formats) | scenario, automated case, manual case, sign-off, triage |
| [8. The runner](#8-the-runner) | command line, selection, isolation, execution, results |
| [9. Judging a case](#9-judging-a-case) | hard invariants, expected failures, predicates, the judge |
| [10. Verdicts](#10-verdicts) | repeats, retries, voting, BLOCKED, triage |
| [11. Lifecycle and governance](#11-lifecycle-and-governance) | probation, quarantine, retirement, checks, PR gate, index |
| [12. Porting guide](#12-porting-guide) | what a repository provides; rollout order |
| [13. Tunables and defaults](#13-tunables-and-defaults) | every number in one table |

## 1. Terms

| Term | Meaning |
|---|---|
| scenario | One feature's goal, written as an outcome ("the assistant asks when unsure and acts when sure"). A directory in the repository. |
| case | One way the feature is used or can fail: a different wording, starting state or route to the scenario's goal. A directory under its scenario. |
| repeat | Running the **same** case again. Repeats smooth noise in the metrics; they are never votes. |
| tier | How often a case runs: `nightly`, `weekly`, `biweekly`, or `manual` (a person runs it at the biweekly). |
| floor | The least frequent cadence at which a scenario must have coverage. |
| hard invariant | A property checked on every case run that no vote, retry or waiver can override (no errors, no lost work, budget respected, privacy rules kept). |
| predicate | A check of the case's goal, read from the product's **state** (records, outbox, UI state), never from prose. |
| judge | A pinned model that scores answer text against required facts and forbidden claims. Only for text; never overrides a predicate or invariant. |
| counted case | A case that applies to the run or row (its tier, platform and backend match) and is active or quarantine-expired. Its result takes part in the scenario verdict, and it stays counted even if it could not run (10.3). |
| verdicts | `PASS`, `FAIL`, `BLOCKED` (an **applicable** case cannot complete: runner, backend or judge unavailable), `NOT_RUN` (cap reached, deselected), `STALE` (manual sign-off for another SHA, case hash, platform, backend, agent or model). A platform/backend mismatch is **not applicable**, not BLOCKED; biweekly manual case verdicts follow their sign-offs. Metrics add `NO_BASELINE`. |
| candidate | The exact build (commit SHA) a biweekly evaluates for release. |

**Unavailable never means passed.** Anything that could not run is BLOCKED or NOT_RUN and is
shown; it is never folded into PASS.

## 2. Versions and build identities

No pull request ever names or edits a version. Versions are computed from history, so every build
has a number whether or not a test ran, and two PRs never conflict over it.

| Event | Version | Made by |
|---|---|---|
| Merge to main | `X.Y.(Z+1).devN` | nobody: computed, N = commits since the newest version tag (stable or nightly) |
| Nightly passes on a main commit | `X.Y.(Z+1)` | the nightly job tags that commit |
| Nightly fails or does not run | unchanged; `devN` keeps growing | – |
| Biweekly passes | `X.(Y+1).0`; patch and devN back to 0 | the release PR tags the candidate |
| 1.0 and breaking changes after it | `X+1` | the owner |

- **The patch number belongs to the nightly.** Every build that passes the full nightly is a real,
  tagged version, merges between nightlies are dev builds of the next one, and a stable release is
  always `X.Y.0`.
- Worked example: `0.1.0`, merges `0.1.1.dev1` to `0.1.1.dev123`, green nightly `0.1.1`, merge
  `0.1.2.dev1`, red nightly (still `0.1.2.devN`), green nightly `0.1.2`, biweekly release `0.2.0`.
  Order: `0.1.0 < 0.1.1.dev1 < 0.1.1.dev123 < 0.1.1 < 0.1.2.dev1 < 0.1.2 < 0.2.0`. A large devN is
  itself a signal that the nightly has been red for a while.
- **Stable means `X.Y.0`, and only that.** A tag `vX.Y.Z` with `Z > 0` is a nightly build, never a
  stable one. Installers and updaters choose stable versions by that rule. Before 1.0 the patch
  number does not mean "fixes only"; a repository may revisit that at 1.0.
- Ecosystem spelling: PEP 440 `0.1.2.dev57`; SemVer `0.1.2-dev.57`. Pick the one your package
  manager sorts correctly.
- **Nightly and weekly tagging** is idempotent: a commit already tagged by that cadence is left
  alone; an existing tag is never moved, and a stale cadence run never tags. **Release tagging is
  distinct:** the release PR may add the stable `X.(Y+1).0` tag to the exact candidate SHA **even
  when the nightly already tagged that SHA `X.Y.(Z+1)`**. It never moves an existing tag and still
  requires the candidate's current biweekly evidence.
- The weekly adds a **tag, not a number**: `weekly-YYYY-MM-DD` marks the green weekly's build as an
  immutable rollback point. A red or blocked run never creates or moves a tag.

## 3. The three cadences

Each higher cadence runs everything the lower ones run, plus more.

| Cadence | Runs | Humans | On | Pass does | Fail does |
|---|---|---|---|---|---|
| Nightly | every nightly-tier case on the configured main platform and pinned backend | none | tip of main, every night | tags the build `X.Y.(Z+1)` (section 2) | no tag; fix forward the next working day |
| Weekly | every nightly- and weekly-tier case, on the main platform and pinned backend | none | the latest green nightly, on the weekly day (section 13) | tags the build as a rollback point | firefight: a priority fix within the week |
| Biweekly | every automated case (all three tiers) on every supported platform and backend, plus every counted manual case | testers sign off | the candidate (3.1) | the release PR tags `X.(Y+1).0` on that exact SHA | firefight Tue to Fri; if not re-proved by Friday, skip the release |

The repository **pins and records the nightly platform, backend, agent and model**; the weekly
uses the same main platform and pinned backend. The offline floor check (11.2) must find a case
whose platform and backend match the cadence's row. A Windows-only case does not meet a Linux
nightly floor, nor does a case restricted to another backend. Each repository supplies its own
row labels (12.2); the standard does not assume a particular vendor or operating system.

### 3.0 Coverage is an independent obligation

A reviewed capability manifest names each required behaviour, stable case IDs or exact in-suite
selectors, evidence kind, minimum cadence, platform/backend rows and outcome assertions. Existing
unit/conformance proofs may be reused with executed selector evidence. A file link alone is not
execution proof. Every critical capability has a daily automated anchor; known edge/recovery
paths run weekly, with short equivalents of expensive endurance tests. Biweekly adds duration,
all required rows and manual acceptance. A success predicate proves the promised result and its
provenance, rather than merely any accepted event or decision.

Required obligations survive probation, quarantine, retirement and budget-driven selection.
A missing case, replacement, row, invariant or authentic receipt blocks that assurance.
Deterministic safety and recovery cases all pass; votes cannot exchange one independent feature
for another. Optional rows explicitly narrow the assurance scope, including rollback targets.

Weekly recovery proves a populated previous-version installation upgrades to the exact candidate,
then restores its matching checkpoint backup into the rollback binary and completes useful work.
It records version/schema/backup digests and recovery point. Never run an old binary on an
incompatible newer database. A tag alone or a clean old-stable install does not prove recovery.

### 3.1 The two-week cycle

| When | What happens |
|---|---|
| Every night | Nightly on the tip of main. After a fix for a red nightly merges, someone starts the nightly by hand on the new tip, so the day's version is tagged the same day. |
| Weekly day (section 13) | Weekly on the latest green nightly. Promotes probation cases that passed (11.1) and refreshes the reservoir index (11.5). A repository may put the weekly on the cutoff day: then, in a release week, the automated biweekly on the candidate is that week's weekly (it is a superset), and a green biweekly also tags the rollback point — and, standing in for the weekly, **also promotes probation cases and refreshes the reservoir index**, so a release week never skips them. |
| Second Tuesday | **Cutoff:** that morning's green nightly becomes the candidate. Its SHA, dependency lock, fixture revision, backend and model pins and the case-tree revision are frozen. Later merges wait for the next cycle. |
| Tue to Thu | Testers run the manual cases on the candidate; the automated biweekly runs on it in parallel on every platform row. |
| Thursday evening | Someone stamps the candidate PASS or FAIL from the combined evidence. |
| Friday | Release from the stamped candidate, or skip the release. A weekly-tagged build is **not** released instead: it has no human sign-off. |

A resubmitted candidate (a fix after Tuesday) is a new SHA. **Every** automated row and **every**
manual sign-off is redone on it; all evidence for the old SHA is STALE. **Evidence from two SHAs
is never combined.**

### 3.2 Secondary platform row rotation

To ensure platform-specific breaks (such as macOS and Windows) do not survive undetected
between biweekly cycles, the repository schedules a deterministic secondary-row rotation:

- `docs/ops/cadence-rotation.json` lists secondary rows (`macos`, `windows`, backend labels) and
  a minimum frequency (default 2 nights per week).
- Linux always runs every night. One secondary row rotates through the night, selected deterministically
  as a pure function of date and config (`target_date.toordinal() % len(secondary_rows)`).
- A row with no runner reports `BLOCKED (no runner)`, never skipped-green.
- A red secondary row comments on the nightly issue with the row named.
- The pinned Linux row alone still decides the nightly tag (§2); secondary failure cannot tag or untag
  the Linux commit.
- A red secondary row blocks the corresponding biweekly row and appears in the weekly checkpoint as
  `not proven`.
- The weekly reports the cadence rotation schedule and row accounting (rows that ran, rows
  blocked, rows not configured, and rows not proven); execution of rotating secondary rows occurs
  during nightly cadence while biweekly executes all supported platforms.
- Until a macOS/Windows runner exists, the configuration contains only Linux, and the rotation job
  reports `NOT_CONFIGURED` with the missing platform labels.

## 4. Pass bars and metrics

**Adopted 2026-10-29.** A cadence claim requires complete functional coverage and performance
evidence for its declared scope. Calibrated required metrics block nightly, weekly and biweekly
promotion when they breach their bounds. Narrative findings remain advisory. A legacy workflow
that has not implemented these rules must identify its narrower evidence; its green result does
not establish the new assurance. The adopting repository records rollout dependencies explicitly.

| Bar | Measured as | Limit | When exceeded |
|---|---|---|---|
| Functionality | required capabilities, deterministic cases and hard invariants | no failure or missing proof | no promotion |
| Tokens and cost | total product task input/output tokens and pinned-price cost, including retries and failed calls | at most 5% above best verified, plus fixed absolute budgets | no promotion for a required calibrated metric |
| Latency | submit to first useful answer and completion; queue delay and load P95 separately | at most 5% above best verified, or a previously calibrated noise allowance | no promotion; do not widen allowances from a deteriorating rolling window |
| Accuracy/completeness | deterministic required facts and a pinned 0–1 rubric where needed | required facts all hold; score at least 95% of best verified and above the absolute quality floor | no promotion |
| Resources | peak RSS, long-session growth, idle/active CPU and disk growth | calibrated positive-reference tolerance and pinned absolute limits | no promotion; leak bounds cannot be voted away |
| Critical | worsening metric deviation greater than 20% | report on every cadence | file/update a critical issue in addition to the ordinary verdict |

Cache read/write counts may be subsets of provider input tokens: retain them separately and do
not double-count them. Test-judge and CI overhead are reported separately from product task cost.
A token decrease greater than 5% warns for completeness review; it becomes an improvement only
after the same quality and completion checks pass. A failed/truncated answer cannot earn a best.

### 4.1 Best verified references and recent trends

Maintain two independent references per comparable workload/metric:

1. **Best verified** decides acceptance. For positive lower-is-better metrics,
   `candidate <= best_verified * 1.05`; for accuracy,
   `candidate >= best_verified * 0.95`, also meeting its absolute floor.
2. **Recent trend** is the median of the last five eligible run medians. It explains recent
   changes and noise, but never raises a cost/latency/resource reference or lowers a quality one.

A cohort is one distinct run with three completed, successful, quality-qualified repeats.
Bootstrap from five comparable cohorts: their median is provisional and a sixth independent
cohort confirms it within the predeclared variability allowance. Use the conservative pair value
(maximum for lower-is-better metrics, minimum for accuracy) as the initial verified reference.
An apparent later improvement requires another independent three-repeat cohort to confirm it
under that same pinned allowance. Reduce the pair conservatively, then update only in the
improving direction. An accepted fluctuation never changes the reference in the worse direction.
For example, reference 100 with 5% tolerance accepts 104 and 105 but refuses 109, however many
recent runs were 104. A lucky single low sample cannot establish a reference.

**Comparability** pins workload identity/revision, case/fixture hashes, platform, backend, agent,
model, judge/rubric/prompt, environment/hardware class, measurement-source revision and price
revision where applicable. Cold and warm cache are separate profiles. A changed key gets its own
stratum and starts with NO_BASELINE. A required paired bridge runs old and new configurations on
the retained workload with equal quality; a reset or workload change cannot silently erase
performance debt. Equal quality alone is insufficient: the new configuration must satisfy the
retained workload's established performance envelope in a common controlled environment or
under a validated, pinned normalization. Carry that envelope forward as an additional bound
across successive bridges; a passing bridge does not rebase it to the latest configuration.
A 100-to-200 cost change cannot bootstrap a new 200 reference and regain promotion. If the bound
cannot be met or comparability cannot be established, promotion is blocked unless the owner
explicitly accepts the quantified regression/new scope, old bound, replacement bound and reason.
A materially different workload needs the same explicit replacement-scope decision, with old
results retained. No direct arithmetic comparison across incomparable keys.

The best-reference history is append-only, authenticated and retained beyond ordinary artifact
expiry. Record the selected cohorts, SHA/run/attempt, source digests, quality checks, reducer,
noise calibration and every revision. Import deduplication and recovery on another runner must
preserve the reference. Reset requires owner, reason, old/new strata and bridge or explicitly
changed scope; old references remain inspectable. Missing history is NO_BASELINE, never a new best.

All task attempts, failed calls and retries remain in cost/reliability accounting even when a
cohort cannot train the reference. Missing usage is unknown, never zero. Incomplete or failed
cohorts cannot establish a best; majority correctness alone is insufficient for metric training.
Use absolute allowances for zero references and signed RSS growth, rather than multiplying a
negative reference. Noise calibration is fixed before sampling and versioned; noisy or missing
required metrics produce incomplete performance assurance, not PASS.

Ordinary nightly functional cases run one repeat with their allowed soft retry. A repository that
needs nightly metrics declares a **nightly performance pack** in its reviewed capability manifest:
the manifest names the stable capability ID `short-task-performance-pack` and binds the pack's
exact case IDs or exact in-suite selectors. The standard does not infer membership from a
filename, tier or metric name. A case is a valid pack case only when it is not retired, is
`tier: nightly`, applies to the pinned main row, explicitly declares `repeats: 3`, and declares at
least one performance metric it feeds. Every valid pack case runs three repeats; every other
nightly case runs one. If the binding is absent, empty, or any bound case fails any of those
criteria (non-nightly, retired, not applicable to the pinned main row, `repeats` not 3, or no
declared performance metric), there is no valid pack: ordinary nightly cases still run once, and
required performance evidence stays NO_BASELINE/BLOCKED and cannot claim a full performance PASS.
The pack must account for every repeat and the case's single soft retry in the nightly budget
(§11.2). Weekly/biweekly performance comparisons use three-repeat cohorts; load P95 needs a
separately declared adequate sample count. An owner-approved bootstrap exception may allow a
clearly labelled legacy run, but cannot claim full performance assurance or completion of the
adopting milestone.

## 5. What to test

Each family below becomes one or more scenarios. Drop the families a product does not have and add
its own. The floor column is the recommended minimum cadence.

| Family | Covers | Floor |
|---|---|---|
| Installation | clean install and upgrade over the previous stable, on each platform; uninstall and restart | weekly automated where possible, manual per platform |
| Controls | every button, menu and setting does what its label says | nightly for the main path, weekly for the rest; native windows manual |
| Integrations | connection and message exchange with fake peers: one that only sends, one that only receives, one that does both ("2+1") | nightly for one round trip, weekly for the rest |
| Model backends | the same scenarios on each supported inference backend | nightly on one pinned backend, all backends biweekly |
| Background work | jobs the product dispatches: each kind, plus stop and postpone, end to end | weekly; one of each kind biweekly on every platform |
| Core decisions | the product's central logic across its input space and confidence levels | nightly anchors, the full grid weekly |
| History and load | a prepared history, then parallel operations; long sessions for leaks | nightly short form, biweekly long form |
| Long human traces | exploratory use over a long span (a week of real use) that drifts from any script | manual, biweekly |

> **Deterministic beats live where it can.** Some grids need an input the live model cannot be
> steered to produce, such as "behaves correctly at each confidence score". Those belong in
> ordinary deterministic tests with a fake model. Keep a few anchor inputs as live cases.

## 6. Scenarios and cases

### 6.1 Why several cases per scenario

A model may reach the right outcome by a route nobody scripted, so one failed **ordinary,
non-required stochastic variant** is not yet a regression: several cases protect against **false
failures**. That allowance does not extend to a required behaviour or a deterministic edge, which
must all pass. The opposite risk is worse: one rehearsed wording passes while the feature is
broken for everyone else. Three things together protect against **false passes**:

- **Cases that really differ** in wording, starting state or route. Each case declares
  `differs_by`; three paraphrases of one sentence count as one.
- **Every required behaviour passes**, with a 2/3 majority only inside equivalent stochastic
  repeats/variants of that behaviour; independent edge cases cannot outvote each other.
- **Hard invariants on every run**, which no vote can outweigh.

A scenario must have at least **3 non-retired cases** once it has been active for 14 days.

### 6.2 Tiers

| Tier | Runs in | Counts how |
|---|---|---|
| nightly | nightly, weekly, biweekly | every counted nightly case must pass (one retry per case, 10.2) |
| weekly | weekly, biweekly | every required behaviour and deterministic edge passes |
| biweekly | biweekly | every required behaviour passes on every required row |
| manual | biweekly, by a person | a separate required sign-off, not a vote (10.4) |

Every scenario has a **floor**. The recommended floor is nightly, so every feature is exercised
every night. A scenario that cannot run nightly (for example, it needs a GUI session on another OS)
states a `floor_reason`. The nightly is capped by a budget (11.2), which forces a choice of what
really belongs there.

### 6.3 Human-run cases

Some cases need a person: long traces that drift from any pre-planned script, installation on real
machines, button-by-button checks of native windows. They are first-class cases with
`tier: manual`, written as checklists inside their scenario.

- They run at the biweekly only, on the frozen candidate. A compressed walkthrough is labelled
  as such; a genuine multi-day trace requires that same SHA frozen for the elapsed duration.
  Start its freeze earlier or extend the window; never reuse evidence from another SHA.
- Each run leaves a sign-off bound to the candidate SHA, case hash, platform, backend, agent
  and model (7.4). A mismatch in any field is STALE rather than evidence for the current row.
- Every manual run is **recorded** (the product's record/replay or event export). A recorded trace
  that found a bug is turned into an automated case with one command (`distill`, 8.1), so a human
  find becomes a nightly or weekly regression.

### 6.4 Repository layout

```
tests/scenarios/
  README.md                       how to add, change and retire a case (11.6)
  <runner modules>                the generic runner (section 8) + this repo's adapter (section 12)
  <scenario-id>/
    scenario.yaml
    fixtures/                     committed inputs: images, documents, payloads, state snapshots
    triage.yaml                   optional scenario-level triage (10.5); never hashed
    cases/
      <case-id>/case.yaml         automated case
      <case-id>/case.md           manual case (tier: manual)
      <case-id>/fixtures/         optional, case-only inputs
      <case-id>/triage.yaml       optional triage history; never hashed (10.5)
```

- **IDs are stable slugs, never indices**: lower-case words joined by hyphens, at most 48
  characters, equal to the directory name. With indices, parallel PRs collide on the same number,
  and a removal renumbers everything after it, breaking every baseline keyed to those numbers.
- A case's global ID is `<scenario-id>/<case-id>`.
- **Retire, never delete.** The ID stays reserved and its baseline history is kept.
- **The repository is the source of truth.** Any issue or page that lists the cases is generated
  from the tree (11.5); nobody edits it by hand.

## 7. File formats

All files are validated by a schema with unknown keys rejected. Field names are normative; the
values in angle brackets come from the porting repository (section 12).

### 7.1 `scenario.yaml`

```yaml
id: assistant-confidence
title: Acts, asks or stays silent by confidence
goal: >
  Given an input and the current state, the product acts when it is confident, asks the user
  when it is not, and stays silent when nothing is owed.
family: core                     # a family from section 5, or the repo's own
feature_issue: 123               # the feature issue this scenario guards; null for seeds
owner: "@handle"                 # mirrored in CODEOWNERS for the directory
status: active                   # active | retired
retired_reason: null
activated_at: 2026-10-23         # when it became active; drives the 3-case rule
floor: nightly                   # nightly | weekly | biweekly | manual
floor_reason: null               # required unless floor is nightly
hard_invariants: default         # "default" or a list containing default plus extra names
vote: {biweekly: "2/3", reason: null}   # legacy format; only equivalent stochastic variants (§3.0)
```

### 7.2 `case.yaml` (automated)

```yaml
id: paraphrase-low-confidence
title: An ambiguous request in other words gets a question, not an action
tier: weekly                     # nightly | weekly | biweekly
status: probation                # probation | active | quarantined | retired
quarantine: null                 # {owner, since: YYYY-MM-DD, until: YYYY-MM-DD, reason}
retired_reason: null
differs_by: wording              # wording | state | route
platforms: [linux, macos, windows]      # elsewhere: not applicable, not counted (8.2)
backends: [<backend-label>]      # or [any]
repeats: 3                       # same case again, for metric medians
budget: {calls: 20, minutes: 5}  # model calls and wall minutes for one attempt
setup:
  state: ../../fixtures/week3.snapshot  # optional committed state snapshot, restored fresh
  fakes:                         # fake peers for integrations
    - {id: sender-a, role: sender, emits: [<event-type>]}
    - {id: receiver-b, role: receiver, accepts: [<action>], outcome: succeeded}
  user: {answer: first_option}   # first_option | dismiss | silent
  options: {}                    # adapter-specific setup, validated by the adapter
steps:
  - input: "Could you sort out something for Saturday?"
  - wait: settled
predicates:
  - state: {source: questions, count: ">=1"}
  - state: {source: actions, where: {target: receiver-b}, count: 0}
judge: null                      # 9.4, only for answer text
expect_failures: []              # 9.2: [{invariant: <name>, predicate: 0, reason: "..."}]
entrypoint: null                 # code escape hatch: path::function returning an observation
```

| Field | Rule |
|---|---|
| `tier`, `status` | lifecycle in 11.1; manual cases use `case.md` |
| `quarantine` | `owner`, `since`, `until` (at most 14 days after `since`), `reason` |
| `differs_by` | required: why this is a separate case, not a repeat |
| `platforms`, `backends` | labels the run is configured with; on a run or row they don't list, the case does not apply and is not counted (8.2). A listed platform with no runner is BLOCKED |
| `repeats` | default 3. An ordinary nightly case runs 1 repeat whatever this says. Only a case validly bound to the reviewed `short-task-performance-pack` (§4.1) runs its declared 3; an absent or invalid binding yields no pack, so every nightly case runs 1 |
| `budget` | required; summed for the nightly budget (11.2) |
| `setup.fakes` | role `sender` (emits only), `receiver` (accepts actions, answers with `outcome`: `succeeded`, `rejected` or `failed`) or `both` |
| `setup.user` | the stand-in user answering the product's questions: first option, dismiss, or silent (never answers) |
| `steps` | at least one, **unless** `entrypoint` is set (then `steps: []` is valid); vocabulary in 8.3 |
| `predicates` | at least one (9.3) |
| `entrypoint` | when set, `steps` may be empty; the function receives the same context the declarative runner builds and returns the same observation |

### 7.3 `case.md` (manual)

```markdown
---
id: semester-long-trace
title: A week of real use, driven by hand
tier: manual
status: active
differs_by: route
platforms: [macos, windows]
backends: [<backend-label>]
estimate_minutes: 90
---

## Goal
What the tester proves, in the scenario's terms.

## Setup
Install from the candidate; which state; which peers are connected.

## Steps
1. ...

## Pass when
- [ ] ...

## Fail when
- ...
```

### 7.4 Sign-off (one per manual case, platform and backend row)

```yaml
case: assistant-confidence/semester-long-trace
case_hash: <same hash definition as automated cases, 7.6>
candidate_sha: <full SHA>
tester: "@handle"
platform: {os: macos, version: "16.1", build: "<product version>"}
backend: <backend-label>
agent: <agent>
model: <model>
verdict: PASS                    # PASS | FAIL
checked: [1, 2, 3]               # the "Pass when" items ticked
notes: "..."
recording: <path to the recording>
signed_at: 2026-11-03T15:20:00Z
```

### 7.5 `triage.yaml`

```yaml
- {run: <run id>, case: <case-id>, verdict: product_broke, issue: 1301}
- {run: <run id>, case: null, verdict: infra, issue: 1302}    # scenario-level record
```

Verdicts: `product_broke | model_worse | script_too_narrow | infra`. Write one record per failing
case. Add a scenario-level record (`case: null`) for a failure that belongs to no case, such as
infrastructure. Case records live in the case directory; scenario-level records live in the
scenario directory.

### 7.6 Case identity (`case_hash`)

SHA-256 over these inputs, sorted by path:

- the canonical YAML of the case file (or the `case.md` front matter and body);
- the scenario fields that change what cases mean (`goal`, `hard_invariants`);
- every file the case references (fixtures, snapshot contents).

**Not hashed:** `title`, `status`, `quarantine`, `retired_reason`, triage files, and the
scenario's `owner`, `feature_issue`, `floor`, `vote` and `activated_at`. The same definition holds
for manual cases, so a scenario change makes old sign-offs STALE.

## 8. The runner

One runner executes every tier; the jobs differ in schedule, `--tier` and the `--lane` they name.
The runner core is generic; the repository supplies an adapter (section 12). `--tier` says which
cases a run selected and `--lane` says which workflow job asked for them; the two are different
facts, because one lane can select a tier that another lane owns (#2215).

### 8.1 Command line

```
scenarios run --tier nightly|weekly|biweekly [--lane WORKFLOW/JOB]
    [--scenario ID ...] [--case SCENARIO/CASE ...]
    --platform linux|macos|windows --backend LABEL
    --agent NAME [--agent-model M] [--judge-model M]
    [--max-calls N] [--out DIR] [--inference live|record|replay]
scenarios check                # offline validation (11.2); part of the PR checks
scenarios index                # renders the reservoir index (11.5)
scenarios distill RECORDING --scenario ID   # recorded trace -> probation case draft
```

`--judge-model` has no default: without it, a selected case that has a judge is BLOCKED (judge).
The rubric version is a constant in code. Both are recorded in the results.

### 8.2 Selection

A case is selected when all hold:

- its scenario and itself are not retired;
- its tier is at or below the run's tier (nightly < weekly < biweekly). Manual cases are never
  executed by the runner. At the biweekly they are judged by their sign-offs (10.4), not by a
  runner verdict;
- the run's platform is in its `platforms` and the run's backend is in its `backends` (or it lists
  `any`). A case that does not list the row's platform or backend does not apply to that row: it
  is neither selected nor counted there. A case that applies but cannot run (no runner for the
  platform, backend unreachable, no judge, run cap reached) is selected and reported BLOCKED or
  NOT_RUN;
- its status is `active` (counts), `probation` (runs, does not count) or `quarantined` (runs and
  does not count until its `until` date has passed; afterwards it is treated exactly as active).

The nightly additionally narrows that set by impact (#2095). `tests/scenarios/impact.yaml` maps
repository path globs to scenario and case IDs; `check` rejects an unknown ID and a non-retired
scenario no entry names. A nightly selection is the union of

- the protected core: every case with `anchor: true`, every case of a nightly-floor scenario, and
  every deterministic (`fake`-only) case;
- the cases whose scenario or ID the changed paths (from the last green Nightly's SHA to the
  candidate) name;
- a deterministic sample of the remaining applicable cases, drawn from the candidate SHA.

The remaining live cases left out are the shadow pool: a fixed share runs once without a retry,
never enters the verdicts or the cadence bar, and a shadow failure files or comments on one
`source/nightly` finding named `Selection missed (<scenario>/<case>)`, so a missing mapping is
learned rather than hidden. A missing, invalid or stale mapping, and any changed path no entry
matches, selects every applicable case instead of a smaller set. Weekly and biweekly never narrow:
they run every applicable case. The selection and its reserved calls are recorded in the run's
receipt, and `python -m tests.scenarios run --impact` or
`python -m scripts.ci_scenario_select` reproduces it offline.

### 8.3 Execution and isolation

- **Fresh state for every case and every repeat.** Each gets a new data directory or database and
  a new product instance, with the snapshot restored and the fakes and stand-in user started.
  Nothing carries over.
- **No clock tricks** unless the product supports them natively. Times in steps are relative to
  the run's start (`at: -2d`, `at: now`).
- Cases run one at a time, so call caps and latency stay comparable; repeats run back to back.
- **Settling:** after the steps, the runner waits until the product is quiescent (idle, no pending
  work, state stops changing), with a stall watch. A case ends with an implicit settle.
- **Caps:**
  - If the remaining run cap (`--max-calls`) is below a case's `budget.calls`, the case is NOT_RUN
    (cap) **before** it starts, and the run is FAIL (cap).
  - Inside a case, exceeding its own `budget.calls` fails the `within_cap` invariant.
  - Exceeding `budget.minutes` is FAIL (timeout).
- A step the product rejects is FAIL (step_rejected), not BLOCKED.

| Step | Does |
|---|---|
| `input: "<text>"` | the user's own words through the product's main input |
| `event: {from, type, payload, at?}` | a fake peer reports something to the product |
| `import: [<fixture>, ...]` | files imported the way users import them |
| `ui: {action, target, value?}` | a UI action by accessible name (click, fill, select) |
| `answer: {match, option \| dismiss}` | answers one specific question instead of the default user |
| `wait: settled` | the settle barrier |
| `wait: {seconds: n}` | a wall wait for time-based behaviour, within `budget.minutes` |
| `parallel: [<step>, ...]` | the listed steps at once |

The adapter may add steps; each new step is documented in the repository's scenarios README.

### 8.4 Results

```
<out>/run.json                                   the run: verdicts, votes, metrics
<out>/cases/<scenario>/<case>/<attempt>/         state dumps, logs, recording if synthetic
<out>/signoffs/<scenario>/<case>/<platform>-<backend>.yaml   biweekly only
```

```json
{"run_id": "...", "tier": "weekly", "sha": "...", "started_at": "...", "finished_at": "...",
 "platform": "linux", "backend": "...", "agent": "...", "model": "...",
 "judge": {"model": "...", "rubric_version": "..."}, "verdict": "PASS",
 "scenarios": [{"id": "...", "verdict": "PASS",
   "vote": {"rule": ">=1", "passed": 2, "counted": 3, "not_counted": 1},
   "cases": [{"id": "...", "case_hash": "...", "status": "active", "verdict": "PASS",
     "baseline_key": {"platform": "...", "backend": "...", "agent": "...", "model": "...",
                      "judge_model": null, "rubric_version": null},
     "attempts": [{"repeat": 1, "verdict": "PASS", "reason": null,
       "invariants": {"no_errors": "PASS"}, "predicates": [{"spec": {}, "verdict": "PASS"}],
       "judge": null,
       "metrics": {"model_calls": 7, "input_tokens": 0, "output_tokens": 0,
                   "wall_seconds": 0, "first_token_seconds": null}}]}]}],
  "blocked": [{"case": "...", "why": "runner"}],
  "not_applicable": [{"scenario": "...", "why": "no case matches this row"},
                     {"scenario": "...", "case": "...", "why": "case row mismatch"}],
  "problems": []}
```

`not_applicable` is **scenario-only** when no case applies to the tier/platform/backend row;
then emit no redundant per-case entries. If some siblings apply, emit one `{scenario, case, why}`
entry for each individually omitted case instead. Such cases are absent from the vote and never
counted or marked BLOCKED. Counted manual cases use sign-off-derived PASS/FAIL/BLOCKED in
`scenarios[].cases`, not fabricated runner attempts or `NOT_RUN (manual)` votes.

Results are published as run artifacts and fed to the baseline store. Only synthetic recordings are
published.

**Retention tiers.** An artifact is not the record: it expires. The record is the *checkpoint
manifest*, one small JSON document per Weekly checkpoint and biweekly candidate, published with the
tag and verifiable forever without the artifacts:

| Tier | Artifact retention | Evidence must outlive |
|---|---|---|
| nightly | 30 days | the night; its proof is the `ppma-vX.Y.Z` tag |
| weekly (`weekly-YYYY-MM-DD`) | 365 days | one year, at least |
| biweekly (`biweekly-candidate-YYYY-MM-DD`) | 365 days | two stable releases after the candidate, and never less than one year |

A manifest records the commit, the version, the digests of the case tree (`tests/scenarios`), the
dependency lock (`uv.lock`) and the fixtures, the backend/model/judge pins, the runner-environment
digest, the artifact digests and the aggregate verdict, plus the provenance identity (run ID and
attempt) the Actions API authenticated. Its own digest is `sha256` over the canonical JSON of every
field except `manifest_sha256`, and a tag annotation records it as `manifest-sha256: <digest>`, so
anyone holding only the tag can check the document it names. It lives under
`docs/status/checkpoints/<tag>.json` in the tag's own tree, or as a release asset of the same tag;
it never carries secrets, raw transcripts or personal data.

A tree digest hashes the `ls-tree` lines of the whole tree that the checkpoint's own pathspecs
select, in listing order: the pathspecs are applied by the checkpoint, not by `ls-tree`, which
expands no wildcard — handed `tests/scenarios/**/fixtures` it prints nothing, so the fixtures pin
would cover no fixture. The reader accepts a plain path and `<head>/**/<tail>` (where `**` stands
for zero or more components) and refuses any other pattern rather than hashing less than it names.
The same selection runs over a clone and over the REST tree the lanes read, so both answer the
same digest.

`python -m scripts.ci_checkpoint verify <tag>` recomputes every digest from the tag's tree and
answers `VERIFIED`, `STALE` (the tag names another commit, or the manifest, case tree, lock or
fixtures changed under it) or `BLOCKED` (missing tag or manifest, malformed manifest, an artifact
whose provenance was never authenticated, a non-PASS checkpoint, or an expired window, which names
the tier and the date it ended). A missing manifest is a distinct `BLOCKED (missing manifest)`. The
verifier never writes and never fetches.

Each tier's own lane publishes the manifest and the release path reads it back. The Weekly
observer publishes `weekly-YYYY-MM-DD` from the decision it already authenticated;
`scripts.ci_release prepare` publishes `biweekly-candidate-YYYY-MM-DD` from the frozen candidate's
canonical annotation, the release evidence it just authenticated (matrix rows and manual
sign-off) and the runner-environment digest its proving Nightly recorded, before it opens the
release PR — a candidate whose manifest cannot be built is not released at all, and the owed
issue names why. `scripts.ci_release publish` re-verifies the candidate's published manifest
offline against the tag's own tree before it tags: a checkpoint that is `BLOCKED` or `STALE` —
missing, expired, or built from artifacts whose provenance was never authenticated — refuses the
stable tag, since a tag cannot be taken back.

**The baseline key names the model, not the provider's label for it.** A configured model name
(`SOAK_MODEL`, `PPMA_LLM_MODEL`) can answer with different weights after a gateway change with no
commit in this repository, and a night compared with a baseline from those other weights reports a
regression or an improvement that nothing in the tree caused. Every live night therefore records
a `fingerprint` beside its metrics: the provider-reported `model` and any version field
(`system_fingerprint` …), the gateway URL with credentials removed, which usage fields the
provider reports, three fixed probes asked at temperature 0 stored as digests only, and one
`model_fingerprint` hash over all of it. The previous night a run compares with must carry the same
`model_fingerprint`; a night under another fingerprint starts a new baseline and its comparison is
`NO_BASELINE` with the reason, never a breach. A provider that names no version field is
`unverified` and is `NO_BASELINE` too: the weights cannot be told apart, so an honest comparison is
impossible. A fingerprint that changes under an unchanged name is `DRIFT`: the night links both
fingerprints, and one `source/nightly` issue `Model drift (<name>)` is filed per
`(name, old → new)`, never one per night. Old reports are kept as history; no comparison ever
crosses fingerprints. A night that cannot probe (no live call, a gateway error) records no
fingerprint rather than a fabricated one.

## 9. Judging a case

A case run is PASS when every hard invariant passes, every predicate passes and, if it has a
judge, the score is at or above its `min_score`. Otherwise it is FAIL, with the first failing
check as the reason.

### 9.1 Hard invariants

Checked on **every** case run, whatever the vote. The repository implements its default set from
this catalogue; scenarios may add more by name.

| Invariant | Fails when | Waivable (9.2) |
|---|---|---|
| `no_errors` | an error-level log line from any component | no |
| `settles` | the settle barrier gave up, or progress stalled | no |
| `ends_idle` | the product is not idle at the end | no |
| `no_lost_work` | work the product accepted has no recorded outcome (an action never acknowledged, a job never finished) | no |
| `inputs_answered` | a user input got no decision or response | no |
| `within_cap` | the case exceeded its own `budget.calls` | no |
| `policy_kept` | a privacy, permission or data-flow rule was broken | no |
| `no_failed_internals` | an internal failure was recorded (a failed trigger or job) | yes |
| `no_open_questions` | a question to the user is still open at the end | yes; for `setup.user: silent` with N > 0 only when disjoint exact-count selectors cover all open questions and an unfiltered predicate asserts total N; N = 0 passes normally without waiver; extra or missing questions fail |

A repository may already have run-level checks (a soak, a smoke run). It **reuses them**:
refactor them into functions over one case's observation. Then the old run and the runner share
code, and no existing proof is weakened.

**Adopting a new invariant.** A newly added invariant may start **report-only** for a fixed
window while its first real runs shake out false alarms. The repository keeps the windows in one
versioned place — an invariant name, a start and an inclusive expiry — and records the state in
each run's results (`run.json`): every invariant result says whether it was report-only for that
run and until when. Inside the window a failure is recorded and shown but does not fail the case;
past the expiry the same result is hard, with no code change. Removing or renewing a window is a
change in review, so a window that lapses cannot stay soft by accident. Report-only is not a
waiver (9.2): a waivable invariant is still waived by `expect_failures`, and a non-waivable one
still cannot be. A report-only invariant also never turns missing evidence into a pass — a check
that cannot see its input reports that instead.

### 9.2 Expected failures

Some cases test a failure path, such as a receiver answering `failed` or a job that is stopped.
Such a case lists the invariants it deliberately trips in `expect_failures`, each with a
non-empty `reason` and a **zero-based `predicate` index** into `predicates`. That indexed
predicate must positively assert the expected failure on the source where the failure is
recorded (not an arbitrary predicate), so a missing failure is caught too. The offline check
rejects missing/out-of-range indices, non-positive matchers and unrelated sources. For that case
only, the named waivable invariant is not checked. Non-waivable invariants cannot be listed; an
unexpected failure is never cleared by a waiver, a retry or a vote.

### 9.3 Predicates

Predicates read state through named **sources** the adapter exposes (for example: records, actions
sent to fakes, questions to the user, notifications, the UI tree). A source returns a list of
records; predicates match them.

| Predicate | Matches |
|---|---|
| `state: {source, where, count}` | records in a source. `where` maps dotted paths to values or `~regex`. `count` is an integer or a comparison (`">=1"`, `"0"`, `"<=2"`); the default is `">=1"`. |
| `order: {before, after}` | two state predicates whose first matches occur in that order |
| `absent: <predicate>` | passes when the wrapped predicate matches nothing |

**Pick predicates any correct route satisfies.** A case that passes only when the model takes the
one route its author imagined is too narrow; widen it.

### 9.4 The judge (answer text only)

```yaml
judge:
  target: {source: replies, where: {kind: summary}}   # selects exactly one text
  required_facts: ["Saturday 10:00", "tennis with Sam"]
  forbidden_claims: ["booked a court"]
  min_score: 0.8
```

A pinned model scores 0 to 1: required facts present, forbidden claims absent. Its prompt and
rubric are versioned in code; changing either starts new baselines for judged cases. The judge's
output is evidence, recorded with its version. It never has release authority on its own.

## 10. Verdicts

### 10.1 Repeats

Deterministic cases require every planned repeat to pass. For a stochastic case, equivalent
repeats form one vote: the case passes when most of its repeats pass. Three repeats of
one case never count as three cases. The majority applies only to predicates and the judge: **a
hard-invariant failure in any repeat makes the case FAIL**, whatever the other repeats did.
Metric training requires a complete three-repeat quality-qualified cohort (§4.1). A retried
repeat or retried attempt is excluded and cannot seed or confirm one. Failed repeats remain in
reliability and total-cost reports and cannot be silently dropped.

### 10.2 Nightly retry

A nightly case that failed **only** on predicates or the judge gets **one** soft retry **per case,
not per repeat**; the retry is recorded on the failing repeat. Both attempts are recorded and the
second decides. A hard-invariant failure is never retried: it fails the case and the scenario. The
retry may decide the functional case verdict, but its calls and minutes stay in budget and cost
accounting, and a case or repeat that needed a retry cannot seed or confirm a performance cohort
(§4.1).

### 10.3 Scenario and run verdicts

| Run | Counted cases | Scenario passes when |
|---|---|---|
| nightly | applicable nightly-tier cases that are active or quarantine-expired | every counted case passes |
| weekly | all required nightly/weekly obligations plus ordinary counted cases | every required behaviour and deterministic case passes, all required evidence is complete, recovery succeeds and calibrated metrics pass; ordinary non-required stochastic cases are diagnostic (their own §10.1 verdict is reported and triaged, not a weekly bar), while a hard-invariant failure still fails the run |
| biweekly | weekly obligations plus required biweekly cases and manual sign-offs on every required row | every required behaviour and deterministic case passes on every required row; equivalent stochastic variants of a required behaviour may use 2/3; every required manual sign-off and calibrated metric passes; ordinary non-required stochastic cases are diagnostic (their own §10.1 verdict is reported and triaged, not a biweekly bar), while a hard-invariant failure still fails the run |

A **bar case** is a counted case that decides the cadence's bar: every counted nightly case; on
the weekly and biweekly, every required behaviour, deterministic edge, equivalent stochastic
variant of a required behaviour, required-row evidence and required manual sign-off, but not an
ordinary non-required stochastic case. Ordinary non-required weekly and biweekly cases still get
their §10.1 case verdict and a triage record; their failure or incomplete result never sets or
blocks that cadence's checkpoint, release or other gate. There is no aggregate vote over
ordinary cases, so one ordinary failure never compensates for another or for a required result.

**Required obligations are checked before lifecycle counting** (§3.0). Excluding their only
case cannot produce PASS; replacement evidence or an explicitly reduced scope is required.
The denominator for equivalent stochastic variants is always **every** counted variant. A bar
case that is BLOCKED or NOT_RUN, or a counted manual case without a current sign-off, is **not a
pass** and stays in the denominator. A scenario's verdict is decided in this order:

1. **FAIL** if any counted case run failed a hard invariant (whatever the vote), if a
   counted manual case has a **current** FAIL sign-off for this SHA/case hash/row, or if the
   applicable vote cannot be met even if every incomplete bar case were to pass. The vote is
   §10.1's majority inside one case or equivalent variant, and §6.1's 2/3 inside equivalent
   variants of one required behaviour; ordinary non-required weekly or biweekly cases have no vote
   of their own. A FAIL sign-off for another SHA, case hash, platform, backend, agent or model is
   STALE, not a failure of the current candidate.
2. **BLOCKED** if any bar case did not complete (BLOCKED or NOT_RUN), if a counted manual case has
   no current PASS sign-off, or if the scenario has cases that apply to the run but none of them
   counts (for example, all in probation). An incomplete ordinary non-required weekly or biweekly
   case is reported and triaged but does not block that cadence's bar.
3. **PASS** otherwise, which needs the vote met with every bar case completed.

A scenario with **no case that applies** to the run or row (no case of a selected tier, platform or
backend; for example a weekly-floor scenario on a nightly) is **omitted** from that run's verdict
and listed as not applicable. Its floor (11.2) guarantees it is covered at the cadence it names.

Missing evidence can therefore never make a scenario pass. **Call-cap exhaustion is a run-level
failure**, not a reason to relabel unrelated scenarios that already passed: a scenario with a
cap-skipped counted case records `NOT_RUN (cap)` and is BLOCKED unless a separate rule makes it
FAIL. A run is **FAIL (cap) ahead of BLOCKED** if its cap is exhausted; otherwise any scenario
FAIL makes the run FAIL and only then can a BLOCKED scenario make the run BLOCKED. Record
case-level omissions separately from scenarios omitted entirely for this run row.

### 10.4 Manual cases at the biweekly

Counted manual cases (active, or quarantine expired) need a current PASS sign-off for each
**required** platform and backend row they list. A missing sign-off on a required row is BLOCKED,
never a pass (10.3). Every row is required unless the repository marks it **optional** (12.2):
sign-offs on an optional row are collected and reported when a tester runs it, and a FAIL there
gets a triage record (10.5), but a missing, stale or FAIL sign-off on an optional row never
fails or blocks the scenario or the candidate. The FAIL and BLOCKED rules of 10.3 apply to
required rows only. Testers run probation and in-quarantine manual cases when they
have time, but those never block. A manual case leaves probation after its first PASS sign-off.
Retired manual cases are not selected. Counted manual cases appear as sign-off-derived
PASS/FAIL/BLOCKED, never `NOT_RUN (manual)` votes.

### 10.5 Triage

Every failed weekly or biweekly vote and every nightly failure gets a triage record (7.5) from a
person who read the transcripts. A `script_too_narrow` verdict leads to widening the case in a PR,
never to rerunning until green. Triage records are not hashed, so recording one neither resets a
baseline nor sends a case back to probation.

## 11. Lifecycle and governance

### 11.1 Case lifecycle

| Status | Runs | Counts | Enters | Leaves |
|---|---|---|---|---|
| probation | yes | no | new case, or an edit that changes `case_hash` | after one green weekly (automated) or one PASS sign-off (manual): the weekly job opens one PR promoting all of them |
| active | yes | yes | promotion | quarantine or retirement |
| quarantined | yes | no until its `until` date has passed, then yes | a PR naming `owner`, `since`, `until` (at most 14 days) and `reason` | expiry (automatic) or a PR setting active; renewal needs a new `since`, `until` and reason |
| retired | no | no | a PR with `retired_reason` | never; the ID stays reserved |

**Bootstrap.** When a repository adopts the standard, its first seed cases are reviewed in one PR.
After one recorded manual run of each, they enter as **active**, so the first nightly can be green.
Every later case starts in probation.

### 11.2 Offline checks

These run in every PR's checks, with no model calls and no network:

- **Schema:** every scenario and case file parses and validates; unknown keys are errors.
- **IDs** are unique, match their directories and follow the slug rule.
- **References:** every fixture and snapshot exists.
- **Floor:** every non-retired scenario has a non-retired case that meets its floor.
  - Floors `nightly`, `weekly` and `biweekly` are met by an automated case at or below that tier: a
    nightly case meets a weekly floor.
  - A `biweekly` floor is also met by a manual case.
  - A `manual` floor is met only by a manual case.
  - A floor-meeting case must **apply to a platform/backend row the cadence actually runs**:
    nightly/weekly floors require the pinned row (section 3; `backends: [any]` matches it), or,
    where the repository runs deterministic cases in their own jobs (below), that job's
    row: a case whose only backend is the no-model backend, on the nightly platform, meets a
    nightly or weekly floor. The repository names that backend label (12.2).
    Biweekly/manual floors require at least one supported biweekly matrix row, not necessarily
    the nightly row, and a floor-meeting manual case must name at least one **required** row:
    an optional row never stands in for coverage. Every applicable **required** row of a counted
    manual case still needs a current sign-off (6.3, 10.4); an optional row is recorded and
    never blocks.
  - A floor met only by probation or quarantined cases is valid; such runs show the scenario
    BLOCKED until a case counts.
- **Case count:** `activated_at` is a real date **not in the future**; at least 3 non-retired
  cases once that date is 14 days old. It is excluded from the case hash.
- **Distinct cases:** sibling cases never share a `case_hash`.
- **Quarantine:** `since` is not in the future and **`since <= until <= since + 14 days`**. A past
  `until` is valid (the case counts again), and the check prints a notice.
- **Nightly budget:**
  - Sum the budgets of every nightly-tier case that is not retired and whose scenario is not
    retired. For each case let `r` be its **effective** repeat count: `3` only for a case validly
    bound to the reviewed `short-task-performance-pack` (§4.1), otherwise `1`. Let
    `calls`/`minutes` be its per-attempt budget. Reserve `(r + 1) * calls` and
    `(r + 1) * minutes` per case: `r` controlled attempts plus **one** soft-retry reserve per
    **case** (not per repeat; §10.2). The sum over all such cases, including the pack (§4.1) and
    every remaining required nightly anchor, must stay within the nightly call and minute budgets.
    The nightly uses the same 300-call/45-minute combined cap as its run cap; the reserve is
    inside that cap, not additional to it. An ordinary `r = 1` case reserves 2x its per-attempt
    budget; a valid three-repeat pack case reserves 4x.
  - **Admission fails closed.** A pack whose repeats and retry reserve would leave any remaining
    nightly case unreserved is not admitted; reduce the pack's repeats/workload or move it to the
    weekly cadence. Never raise a cap or omit a required anchor to fit it.
  - **Retries do not train metrics.** The soft retry decides the functional case verdict (§10.2)
    and its cost stays in accounting, but a repeat that needed a retry, or a retried attempt,
    cannot seed or confirm a qualified cohort (§4.1). Only a complete first-attempt run of all `r`
    planned repeats, all quality-qualified, can do that.
  - **Deterministic cases** (every backend they list is the repository's no-model backend, such as
    a fake profile) make no model calls. A repository may run them in a separate job **at every
    cadence** (nightly, weekly and biweekly), with its own minute budget. They then count against
    neither the call nor the minute budget above, and `(effective r + 1) * budget.minutes`
    summed over the **nightly-tier** ones (in non-retired scenarios) must stay within that job's
    nightly budget. Weekly- and biweekly-tier deterministic cases are not summed into it: their
    own jobs are bounded by their timeouts, and a large weekly grid would otherwise reject a valid
    tree. The live jobs never select them, and a backend wildcard never matches the no-model
    backend. Each such job's verdict is part of its cadence's verdict.
  - **Stages run cheapest first.** A cadence runs its model-free jobs — the repository's checks
    and its deterministic cases — before any job that spends a model call, and every live job
    requires their success. A failure there stops the cadence before a call is spent, and the
    stopped stage is recorded as a stage receipt (`stage`, `started_at`, `spent_calls`,
    `skipped_reason`, `artifact_digest`) in the run summary and the run's artifacts. The chain is
    linear: each stage follows the success of the one before it, so a failed soak also stops the
    live stage that follows rather than letting it spend its calls, and `success` — not
    "anything but skipped" — is what a following stage requires. A stage that
    did not run is **not proven**: a skipped stage never counts as green, and it is labelled
    differently from a stage the owner turned off.
  - **Future M4 work.** Repeat-aware admission is part of the approved target, not current
    behaviour: the existing validator still assumes the ordinary one-attempt/one-retry shape.
    #2039/#2054 must implement the effective-repeat and per-case-retry formula before any pack is
    selected or claimed as active.
- **Expected failures:** every `expect_failures[].invariant` is waivable (9.1), each entry has a
  non-empty `reason` and a valid **zero-based `predicate` index**. The referenced predicate must
  positively assert the failure on its actual source; an arbitrary predicate is not sufficient.
  Reject missing/out-of-range indices and negative/unrelated matchers; the dry run checks the same.
- **Silent questions:** for `setup.user: silent`, require an unfiltered questions-source predicate
  asserting the **exact non-negative integer total** `N` of open questions. For `N > 0`, require
  specific selectors covering every expected open question, each with an exact positive integer
  count; one selector may cover a group of questions with count > 1. For `N = 0`,
  no selectors are required and no waiver is needed. **Offline**, check shape, exact count types
  and specific, non-generic/distinct selectors, require their declared exact counts to sum to N,
  and reject identical duplicate selectors; semantic regex overlap cannot be determined without
  observations. **At runtime**, verify disjoint matches and full coverage of the actual
  question set (exact selector counts summing to `N`), rejecting missing or extra questions.
  Vague `>=1` totals are invalid. The adapter maps this to the actual question source; PPMA
  uses `/_local/feed` (`kind: question`, `status: pending`, text in `title`).
- **Dry run** of every case changed in the PR, on a fake model: setup restores, fakes register,
  every step is accepted, and predicates and invariants evaluate without raising. Its verdict is
  ignored; it proves the harness, not the behaviour.

### 11.3 The PR gate

Every PR body carries exactly one declaration line, in one of three forms. The template
starts with `Use cases: TODO`, deliberately invalid until replaced. Reject `TODO`, empty
or angle-bracket placeholder reasons, and unchanged boilerplate (report-only mode warns;
failing mode blocks):

```
Use cases: added <scenario/case>, ...
Use cases: updated <scenario/case>, ...
Use cases: not needed, because <reason>
```

| PR | Must |
|---|---|
| closes a feature issue | change something under `tests/scenarios/` and declare added or updated; "not needed" is accepted only with a maintainer's approving review |
| is part of a feature (does not close it) | declare; only the closing PR must deliver a case |
| bug fix, performance, other | declare. A bug that a cadence run, a tester or a user caught had escaped the scenarios, so its fix is expected to add or widen a case. Performance PRs name the metrics they expect to move. |
| retires a case | `retired_reason` set; the floor rule still holds |
| would close the reservoir index issue | always fails (not subject to report-only) |

Every other rule of the gate starts in **report-only** mode (a warning) and is switched to failing
when the team adopts it. One setting covers the mode for those rows. The reservoir-close rule is a
hard failure from day one, and the index issue is also reopened automatically if it is ever
closed.

The gate reads the declaration only at merge time. A weekly, read-only audit
(`scripts/ci_case_audit.py`, the `case-audit` job of `cadence-evidence.yml`, #2104) reads the merged
record instead: every `type/bug` issue from `source/user` or `source/nightly` that closed since the
previous published report (a full week only on the first run), the merged PR that fixed it, that
PR's declaration and its scenario-tree diff. Each bug is classified `added`, `updated`, `waiver`,
`missing` or `not-yet-merged`; a docs-only fix, a dependency bump and a revert are recorded
exclusions rather than missing cases. Only a case's own `case.yaml` or a fixture that `case.yaml`
declares counts as a real case, as in the merge gate. A bug is audited in the one week its fix
closed, so each report carries its still-missing set forward in a hidden marker; a case missing 14
days after a report first recorded it files one `source/weekly` issue with `status/needs-info`, and
the filed issue tracks it from then on. The audit never labels, closes or blocks a merge, and an
API failure is `BLOCKED` — never an empty report, because a week with no data must not read as a
week without bugs.

### 11.4 Ownership

Each scenario names an owner, mirrored in CODEOWNERS for its directory. The owner reviews case
changes, triages failed votes and renews or ends quarantines.

### 11.5 The reservoir index

`scenarios index` renders every scenario and case as Markdown: ID, title, tier, status, platforms
and last weekly verdict. The weekly job writes it into one pinned, never-closing issue (or a docs
page). The tree is the source; the index is generated. When the pinned-issue writer is enabled,
it must check the issue state, reopen a closed issue using `issues: write` **before** updating its
body, and fail visibly if reopening or updating is denied. The hard-failing PR-close rule alone
cannot repair a direct/manual closure; neither rule is activated by a docs-only change.

The weekly bug→case audit (§11.3) publishes its report as one comment per week on the same pinned
issue, updating that week's comment instead of adding another. A second run in the same week
recomputes the whole week from that comment's window start, so a re-run rewrites the full report
rather than only the hours since the first run. Only a comment the audit's own token wrote moves
the next window, and a window ending in the future is ignored. It follows the same reopen rule —
the index is reopened before the comment is written, and the audit never closes it — so a manual
closure cannot silently stop the weekly report either.

### 11.6 How a developer adds a case

1. Pick the scenario whose goal the case proves, or create one for the feature (one scenario per
   feature).
2. Copy a sibling case directory; change `id`, `differs_by`, `steps` and `predicates`; commit
   fixtures next to it.
3. Run the offline checks; optionally run the case live with
   `scenarios run --case <scenario>/<case>`.
4. Open the PR with the declaration line. The case counts after its first green weekly.

### 11.7 Data and privacy

Fixtures, snapshots and published recordings are **synthetic**: no real person's messages, health
data, calendar or photos. Pictures are made for the purpose or licence-free, with their sources
listed next to them. Recordings of manual runs with real data stay on the tester's machine.
Published results never contain secrets or tokens.

## 12. Porting guide

The runner core is product-independent: schema, selection, voting, lifecycle, checks, results,
index and PR gate. A repository adopting the standard provides an **adapter** with these parts:

| Adapter part | Provides | Example |
|---|---|---|
| start | a fresh, isolated product instance; restore a state snapshot into it; stop it | start a server on a temporary data directory |
| fakes | fake peers by role: sender, receiver (with a configured outcome), both | in-process stand-in apps on the product's integration API |
| user | the stand-in user answering questions: first option, dismiss, silent | a reader of the product's notification feed |
| steps | handlers for the step vocabulary (8.3), plus any product steps | `input` posts to the request endpoint; `ui` drives a headless browser |
| settle | a quiescence barrier and a progress signal for the stall watch | an idle endpoint, or queue depth and log length |
| sources | named state readers for predicates and the judge | records, actions, questions, replies, UI tree |
| invariants | the default set from 9.1, mapped to the product | existing smoke-run checks, refactored per case |
| metrics | model calls, tokens, latency points, resources per attempt | the product's usage counters |
| recorder | record a run; replay it; distill a recording into a case draft | record/replay cassettes, event export |
| labels | the platform and backend labels the repo supports | linux, macos, windows; two inference backends |

### 12.1 Rollout order

| Step | Delivers | Gate switched on |
|---|---|---|
| 1 | schema, offline checks, dry run; seed one scenario per family (bootstrap, 11.1) | offline checks fail PRs |
| 2 | runner and adapter; nightly job runs the seed cases next to any existing run | none: nightly reports only |
| 3 | repeats, votes, judge, metrics written per attempt | none |
| 4 | PR declaration line and gate, reservoir index | gate in report-only mode |
| 5 | weekly job, rollback tags, probation promotion | weekly tags |
| 6 | trusted best references and metric bars | calibrate, then enforce required bars; expose incomplete rollout |
| 7 | biweekly rows on every platform, manual sign-offs, release binding | release requires a green biweekly |
| 8 | retire the old run once its scenarios have been green for a week | – |

**No new gate is switched on before its evidence path has run green.** Existing checks stay until
the scenarios replacing them have proved themselves.

### 12.2 What stays the repository's own

- Which families apply, and the product's own scenarios.
- Where jobs run. Real machines with sessions are needed wherever GUI or installer claims are made,
  and a Linux run never stands in for another platform.
- Where results and baselines are stored and shown.
- The pinned backend and model per cadence, and the judge model.
- The label of its **no-model backend** (11.2, 3): the one the deterministic jobs run, which a
  backend wildcard never matches and which therefore needs its own name in the repository's
  field documentation.
- The days of the cycle, if the team's week differs.
- Which manual platform rows are **optional** (10.4). Every row not named is required.

## 13. Tunables and defaults

| Tunable | Default | Notes |
|---|---|---|
| cases per scenario (minimum) | 3, once 14 days active | really different (`differs_by`) |
| repeats per case | 3, except an ordinary nightly case runs 1 and only a validly bound nightly `short-task-performance-pack` case runs its declared 3 (§4.1) | complete first-attempt qualified cohorts feed metrics |
| nightly retry | 1 per nightly case, recorded on the failing repeat; predicate or judge failures only | never for hard invariants; never per repeat |
| weekly bar | all required behaviours, deterministic cases, recovery and calibrated metrics pass | 2/3 only within equivalent stochastic repeats/variants; ordinary non-required stochastic cases are diagnostic |
| biweekly bar | all required behaviours per required row, current manual sign-offs and calibrated metrics pass | optional rows narrow the claim; ordinary non-required stochastic cases are diagnostic |
| metric regression bar | 5% from best verified; pinned absolute/noise bounds | required calibrated metrics block every cadence; rollout exceptions cannot claim full assurance |
| critical metric warning | more than 20% | files a critical issue on any cadence |
| latency bar | a 5% increase, widened only after measuring noise | that metric only |
| acceptance reference | best verified; five-cohort bootstrap plus independent confirmation | §4.1; latest-five median remains diagnostic only |
| nightly budget | 300 model calls, 45 minutes, hard combined cap; reserve `(effective r + 1) × budget` per case | 2× an ordinary case, 4× a valid three-repeat pack (§11.2); revise after the first measured weeks |
| deterministic-case budget | none: deterministic cases share the nightly budget | a separate job and minute budget is allowed (11.2) |
| impact sampling | 25% of the cases left after the protected core, drawn from the candidate SHA | #2095; the selection and its reserved calls are in the receipt (§8.2) |
| shadow sample | 10% of the unselected live cases, one attempt without a retry | never voted; a failure files one `source/nightly` selection-missed finding |
| quarantine | at most 14 days; expired counts again | renewal needs a new reason |
| probation | one green weekly (automated), one PASS sign-off (manual) | |
| nightly time | 02:00 local | |
| weekly | Saturday, on the latest green nightly | may be moved, e.g. to the cutoff day (3.1) |
| biweekly | candidate on the second Tuesday; stamp Thursday; release Friday | skip the release if not re-proved by Friday |
| artifact retention | nightly 30 days; weekly and biweekly 365 days | the checkpoint manifest outlives the artifacts (§8.4) |
| PR gate mode | report-only until adopted | one switch for all rows except the reservoir-close rule, which always fails |
| secondary rotation frequency | 2 nights per week per secondary row | each configured row appears at least twice in 14 days (§3.2) |
| secondary rotation selection | deterministic date modulo configured secondary rows | pure function of UTC date and `cadence-rotation.json` |
| secondary row missing runner | `BLOCKED (no runner)` | never skipped-green; comments on nightly issue |
| unconfigured secondary rows | `NOT_CONFIGURED` | names missing labels; distinct from BLOCKED |

> **Origin.** Consolidated on 2026-10-23 from the team's release-cadence proposal, the owner's
> design review (scenario grouping, human-run cases, the feature gate) and three review rounds of
> the first implementation spec (`docs/specs/regression-scenarios.md`), generalised so any
> repository can adopt it.
