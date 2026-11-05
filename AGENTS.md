# AGENTS.md — PPMA

Canonical guide for every agent (Claude Code, Codex, opencode, …) and human working in this repo.
`CLAUDE.md` is a symlink to this file. Keep this file short and current; put depth in `docs/`.

## 1. What this repo is

**PPMA — Persistent Proactive Management Agent.** An agent that manages open-ended projects
(a semester, a course, a thesis, a lab) persistently and proactively. It is built memory-first: its
first-class citizen is a project's *living state* (memory, materials, status), not a goal. Anything
that happens is an **event**; PPMA propagates it through state and acts proactively by sending
**commands** to apps. Goal-driven agents are bounded, sandboxed tools PPMA launches; their outputs
are proposals until PPMA's Epistemic Core accepts them. Memory is the means; management is the job.

Naming: older docs say "Persistent Proactive Memory Architecture" (arch doc, Wavefront deck) or
"Proactive Project Manager Agent" (v13 deck). Same project; renamed 2026-10-08. Don't flag it.

This repo contains PPMA itself (`src/ppma`) and the **north contract** that apps build against. Apps live in
separate repos, one repo per app suite; apps in a suite are independent (ADR-0001, ADR-0012). PPMA works at the *harness level*: it uses external models (LLMs,
JEV-class System-1 models, vision models) through swappable adapters and depends on none of them.

## 2. Status (keep updated)

Every change worth knowing gets a status entry: a new file `docs/status/YYYY-MM-DD-<slug>.md`
holding one bullet, `- YYYY-MM-DD — **What is now true (#n)**: …` (how: `docs/status/README.md`).
Never edit this list by hand: one file per entry means parallel PRs never edit the same lines
(#809). Every night `scripts/ci_status_summary.py` (#731) folds the entry files, and any dated
entry still in this list, into one **Since the last nightly** entry here, through a PR; it moves
them verbatim to `docs/status-log.md` and deletes the files. The ten newest summaries stay here;
changes since the last night are in `docs/status/`. Each entry describes what was true on its
date; `ARCHITECTURE.md`, the ADRs and the specs say what is true now.

- 2026-11-04 — **Since the last nightly** (28 changes, in `docs/status-log.md`): Checkpoint releases
  now publish and offline-verify durable manifests: Weekly PASSes attach <tag>.json, and
  scripts/ci_release prepare builds biweekly-candidate-YYYY-MM-DD.json before the PR, with
  scripts.ci_release publish refusing BLOCKED/STALE checkpoints (#2100). Weekly credential guards
  reject segmented provider tokens while preserving ordinary row IDs (#1284/#2280/#2282). Reviewed
  results settle through lifecycle.next_step (#1519), timed-out dispatches carry PPMA observed: …
  evidence (#2240), and scripts/ci_regression_metrics.py enforces best-verified historical baselines
  (#2053). The scenario runner executes answer, parallel and bounded waits, with new
  connector-smoke, runtime-restart, data-backup-restore, workers-lifecycle and gui-controls rows
  (#2040/#2041/#2042/#2044/#2045/#2048/#2051). Commander decide asks use pointer open_work lines
  (#2296), ppma attention --days N reports north-star metrics (#181), core.facade.commits.decision()
  and owner/bookkeeping paths record zero-cost bases (#2309/#2310), and code.open_issue exists
  (#1991). Added Apache-2.0 LICENSE and metadata (#2290).

- 2026-11-02 — **Since the last nightly** (14 changes, in `docs/status-log.md`): Weekly/candidate
  observer receipts now preserve audited fields and fail closed on malformed rows; ambiguous ref
  POSTs no longer claim created: true, and exact-ref PASS stays idempotent (#1284). Cadence
  preflight writes authenticated env.json, compares docs/ops/cadence-environment.json, marks
  env_sensitive cases NOT_COMPARABLE on environment_drift, and rotates secondary rows from
  docs/ops/cadence-rotation.json (#2098, #2102). PooledAgent stamps deadline-less System-1 asks with
  AskBudget.max_seconds or ask_seconds, so gates refuse late asks with BudgetExhaustedError (#154).
  Advisory regression publisher rejects hidden physical attempts before staging run.json (#1287),
  and Nightly E2E reuses earlier artifacts only when run, SHA, job and window agree (#1293, #1708).
  Candidate-tree fetch passes GitHub auth via curl stdin, not argv (#2098, #1287). Selector reports
  4 selected, 1 shadow with new backends-same-answer/url-key-second-question (#2095); ADR-0033
  Amendment 3 is accepted (#447).

- 2026-11-02 — **Since the last nightly** (8 changes, in `docs/status-log.md`): The settings walk
  now lets a local predicate name interruptions (/_local/interruptions) in
  tests/scenarios/shapes.py; gui_browser fill accepts spinbutton, a wait: settled follows the Eager
  preset, and settings-controls stays probation pending #1283 (#1293). nightly.yml gains gated
  seed_failure/seed_authorization lanes and cache-trial.yml runs ci_cache_trial.py; reinstall
  tools/ci/gate-job-started to admit it (#2096, #1959). Stage-B now maps uv.lock to
  mirrors.aliyun.com in e2e-evidence.yml, derives route budgets via ci_route_budget.py, and
  normalizes platform names so real receipts can prove release-matrix rows (#1284). The biweekly
  observer blocks scheduled Cadence runs outside the 36-hour Tuesday window; requests_answered
  requires delivered, decision-pinned answers (#2095). Desktop splash, start error, and question
  windows use APP_ICON (#1629).

- 2026-11-02 — **Since the last nightly** (7 changes, in `docs/status-log.md`): LocalRouterAgent now
  keeps an EstimateRatio sliding window per EngineIdentity and runtime build, scaling static token
  estimates after 5 samples (#2121), while MoneyAgent reserves 2 × ceiling only for JsonShape asks
  on re-asking adapters and 1 × otherwise, bounded by CallCap (#2122). The dispatch roster now uses
  declared or runtime-detected tiers, returns None with effort_unmet instead of models[0], and
  treats tier=None as no comparison basis (#2126). The trusted observer blocks a
  digest-authenticated NOT_DUE candidate-inputs receipt and rejects scheduled Weekly runs outside
  the 36-hour Tuesday window (#1284). Failed outcome wakes still deliver Rule 18 failure notices
  (#1101), and the advisory run.json producer fails closed on any physical attempt for probation,
  quarantined or retired cases (#1287).

- 2026-11-01 — **Since the last nightly** (18 changes, in `docs/status-log.md`): #2054's report-only
  complete-cadence consumer fails closed on missing candidate/best-reference token pairs,
  self-asserted retries, hidden retry usage and sharp token drops, requiring an independently
  authenticated physical-attempt ledger; synthetic tests cover boundaries, though no production
  verifier or release authorization exists. #2223/#2229 let the Feed and `ppma deliveries`/`ppma
  promote <delivery>` activate withheld publications through `POST /_local/deliveries/{id}/promote`.
  #2227 saves per-target promotion policy in `~/.config/ppma/promotion.json`. #2239 makes mission
  wall time configurable via `PPMA_MISSION_SECONDS`/`mission_seconds`, with `hard` doubled. #1518
  adds `core.mission_control.consistency.diagnose` and refuses recovery on inconsistent records.
  #1284 makes stable-ref audits report-only and run-bound; #1157 refuses `app:*` intake when a
  manifest has no filterable event types. SHA-bound mission trace merged PR #2188, exposing #2237.
  OpenCode F1 pin validation rejects manifest/evidence omitting the same model/source/fixture field;
  F2–F5 pending.

- 2026-10-31 — **Since the last nightly** (12 changes, in `docs/status-log.md`): Delivery targets
  can now withhold activation and promote via PromotableDelivery.promote, PPMA_DELIVERY_PROMOTION,
  or POST /_local/deliveries/{id}/promote; promotion is idempotent and failures leave delivery
  succeeded (#2211). PR CI gains advisory scenarios-fake running python -m tests.scenarios run
  --tier biweekly --agent fake --agent-model fake --backend fake --platform linux --max-calls 0, not
  in REQUIRED_CHECKS (#2202). Stage-B offline pins oasdiff 1.33.0, writes the scripts/ci_api.py
  contract-tags baseline, exports BREAKING_ARGS=--tags-dir, and records specific block reasons
  (#1284). Owner and peer controls now use lifecycle.next_step; locks.plan_locks decides conflicts
  (#1519). scenario-execution.json adds --lane <workflow>/<job> (#2215), and mission results append
  content-free PPMA observed: evidence (#1466). The Windows install row is now manual
  windows-stable-manual (#2208), and Weekly refusal diagnostics list counted failures first and name
  probation failures with durations (#1284, #1922).

- 2026-10-31 — **Since the last nightly** (6 changes, in `docs/status-log.md`):
  scripts/ci_cache_trial.py now separates cold from warm cache behavior for one OpenAI-compatible
  model; --plan sends nothing, and live runs need --authorize RUN_BOUNDED_CACHE_TRIAL and
  --max-calls, with failures ending in a PARTIAL report (#1959). The Git & GitHub connector installs
  HTTPX's SOCKS extra for all_proxy=socks5://… logins (#2185). Stage-B now uses the pool's uv or
  falls back to setup-uv at 0.13.6, with bounded steps and a 255-minute job cap (#1284).
  Authenticated metric staging retries transient unlink failures and warns once without masking
  reports (#1287). nightly.yml adds evidence-only scenarios-live (#2095), and cadence-evidence.yml
  adds a promote job opening one scenario-promotion/weekly PR after green Weeklies (#1370).

- 2026-10-31 — **Since the last nightly** (7 changes, in `docs/status-log.md`): The nightly fetch
  guard's offline tests reject commented or unresolved script inventories, and Stage-B is sized for
  two bounded attempts with timeout --kill-after=30 1200, a 50-minute step, and a 225-minute job
  (#1284), while the SHA-pinned E2E executor uses a 120-second uv HTTP timeout (#988). #1287 keeps
  complete advisory metric reports when private temporary-file removal fails. #2165 reopens refused
  claims on owner handover or renewed app offer and limits Worker selection without an exact work
  key to about links, so document retries do not inherit unrelated tasks. #1293 and #1708 make the
  E2E board validate SHA-first gui-report artifacts and real-app receipts. #1288 adds report-only
  scripts/ci_release_report.py, uploading release-matrix-<sha>-<run_id>-<attempt> with
  release_allowed: false; the candidate still needs real receipts and the owner's sign-off.

- 2026-10-31 — **Since the last nightly** (16 changes, in `docs/status-log.md`): Nightly impact
  selection now exists in `tests/scenarios/impact.yaml`, validated by `python -m tests.scenarios
  check`; `scripts/ci_scenario_select.py` and `python -m tests.scenarios run --impact
  --changed-paths-file ...` select the protected core plus changed-path cases and a reproducible 25%
  sample, recording `scenario-execution.json` (#2095). The weekly bug-fix audit
  (`scripts/ci_case_audit.py`, `case-audit` in `cadence-evidence.yml`) now carries missing cases
  across reports, escalates after 14 days, and ignores retired coverage (#2104, #2149 F6). Claims
  now settle app-side, keeping in-flight commands on `Hold.claims` and retrying failed claims after
  `CLAIM_RETRY` (#2109). `gui_browser` `local` predicates read `/_local/timezone` and
  `/_local/proactivity`; the weekly `settings-controls` case pins `Asia/Shanghai`/`Eager` (#1293).
  The Weekly `release-matrix` publishes report-only `BLOCKED` evidence (#1288), release scripts
  fetch import closures (#2168), and #1284 repairs nightly guards and adds a read-only GraphQL
  preflight.

- 2026-10-31 — **Since the last nightly** (5 changes, in `docs/status-log.md`): Weekly
  runtime-recovery cases now cover runtime-engine-outage and runtime-delivery-recovery via
  runtime_entrypoint.py::run_case, including gateway-429-retries-connected,
  crash-mid-ingest-loses-nothing, and outage-pending-then-restored (#2048). Gate queue auto and
  merge now wake only from posted PR comments carrying <!-- ppma-gate:evaluate -->; edits and
  deletions start no run (#2150). test_a_moved_reminder_follows_the_commitment captures Friday
  before the move request and accepts both Friday readings, pending a fresh make live run (#2154).
  ci_weekly_proof.main() returns zero after publishing valid FAIL/BLOCKED observations, leaving
  verdicts in proof.json (#2155). core.artifacts.MissionArtifacts.recent matches stored
  workspace-relative paths then file names, so brief.md resolves beyond recency and update.md does
  not match date.md (#1388).

## 3. Read before working

| Task | Read |
|---|---|
| Anything | this file, `ARCHITECTURE.md` §2 and §11 |
| Contract / API | `docs/contract.md`, ADR-0003…0007, ADR-0011 |
| Core components | `ARCHITECTURE.md`, ADR-0008, 0009 |
| Models, harnesses, storage | `ARCHITECTURE.md` §3, ADR-0008 |
| The Core's model questions | `docs/specs/epistemic-core-v0.md` §13 and `epistemic-core-v0-prompts.md` |
| CI, tooling | ADR-0010, §10–11 below |
| Product intent ("why") | `docs/vision/wavefront.md`, `docs/vision/concept-v13.md` |

`docs/vision/*.html|.pptx` are bundled originals agents cannot read; use their `.md` extractions.
Where vision docs and `ARCHITECTURE.md` + ADRs disagree, the latter win.

If a path or command in this file does not exist yet, it is **planned**. Do not invent it silently:
create it as specified here, or ask. Fill a stub module in place rather than adding a sibling.

## 4. Invariants — never violate

If a task seems to require breaking one, **stop and ask**, or propose a superseding ADR.
Do not work around them (no import-linter ignores, no "temporary" bypasses).

1. **Apps report facts; PPMA decides.** Apps never send commands to PPMA.
2. **One ingestion path.** All app→PPMA traffic is events on `POST /v0/spaces/{space}/messages`.
3. **Epistemic Core is the sole commit authority.** Only `ppma.core.commit` imports the
   storage write ports (`ppma.storage.ports.write`).
4. **Missions propose, never commit.** `ppma.missions` never imports `ppma.storage` or
   `ppma.core` (memory included).
5. **Engine independence.** Vendor SDKs (`anthropic`, `openai`, JEV/TypeSafe SDK,
   `claude_agent_sdk`, …) are imported only under `ppma.hyper_agent.adapters` and
   `ppma.storage.adapters`.
6. **No component imports an adapters package.** Ports never import their adapters; only
   `ppma.bootstrap` wires adapters to ports.
7. **Contracts are independent.** `ppma_contracts` imports nothing from `ppma`; its only runtime
   dependency is Pydantic.
8. **The contract is public API.** Breaking changes need a version bump + CHANGELOG entry.
   Consumers ignore unknown fields/types (tolerant reader), so additive changes are non-breaking.
9. **Provenance is always recorded** internally for every belief, decision and command.
10. **Emitted confidence is calibrated** — P(command correct as issued). Never pass raw LLM
    self-reported confidence to apps.
11. **User-pinned settings are never overridden** by learning (`policy.set_threshold` must not
    touch pinned entries).
12. **No real model calls in tests or PR CI's checks** (`make check`, `hygiene`). Use `fake`
    adapters. Real-model tests are marked `@pytest.mark.live`. The one model call a PR gets is the
    OpenCode review, its own workflow outside the checks; its verdict feeds the automatic route to
    `merge-gate` (ADR-0021 Amendment 3).

Invariants 3–7 are enforced by `lint-imports` (config: `[tool.importlinter]` in `pyproject.toml`),
plus the layer order `api > runtime > (core | missions) > (hyper_agent | storage) > common`: a
layer may import layers below it, never above; `|` siblings may not import each other.
`ppma.core.surface` imports no other `core` module and no other component; `common` imports
nothing. #152 replaces the layers with independence contracts. 8 is enforced by the contract step
in CI.

## 5. Repo map

```
AGENTS.md            this file (CLAUDE.md → symlink)
ARCHITECTURE.md      maintained architecture: components, invariants, code map
Makefile             make check = exactly what CI runs
pyproject.toml       uv workspace root; ruff, mypy, pytest, import-linter config
docs/
  contract.md        north contract v0
  adr/               decision records — index in adr/README.md
  specs/  plans/     design specs and implementation plans
  vision/            original decks (+ .md text extractions); historical, see vision/README.md
  architecture/      system-map.svg (the picture in ARCHITECTURE.md §2)
contracts/           dist `ppma-contracts` — Pydantic source of truth, published
  src/ppma_contracts/  envelope, standard types, manifest, http route table, …
    catalog.py         models exported to JSON Schema
    http.py            route table → openapi.json
  scripts/export.py    `make contracts` / `make contracts-check`
  generated/           openapi.json, schemas/*.json — GENERATED, never hand-edit
  CHANGELOG.md
conformance/         dist `ppma-conformance` — black-box tests against any backend URL
  src/ppma_conformance/suite/   tests; run with `pytest --pyargs ppma_conformance.suite`
src/ppma/            one directory per component (ADR-0023); ARCHITECTURE.md §3 has the old→new table
  api/               API: FastAPI binding of the contract (thin, no domain logic); serves the GUI
                     at /app/ (gui.py, gui_assets/)
  runtime/           Runtime: service, lanes, delivery, dispatches; ingress/ (doorbell, router),
                     timers/ (activation, scheduler), observe/ (tap, activity, owed, export: /_local reads)
  core/              Epistemic Core: core.py (the Core seam), commit, calibration, expiry, asking, views;
    facade/            EpistemicCore, the facade the Runtime holds: one commit per handle
    ingestor/          gate → extract → jurisdiction, batch intake, trimming
    commander/         wakes, plans, tools, the exit check
    surface/           entries, primitives, verbs, categories, rendering (pure)
    plugins/ skeleton/ categories, verbs, usage, the guide as state records; the permanent record + explain
  missions/          Missions (scope: #169): sandbox, worker, result staging
  storage/           Storage: ports/ (read.py / write.py — write ports importable only by core.commit)
    adapters/          in-memory, SQLite
  hyper_agent/       HyperAgent: ports/ (ask, Harness, errors, types)
    adapters/          agents/ (fake, claude_code, openai_compat + llm_client, replay, routing), harnesses/ (ask),
                       replay/ (cassette) — with storage/adapters, the only home of vendor SDKs
  common/            boundary types and Protocols (empty until #152)
  bootstrap/         composition root: config → adapters (data_dir.py, suite_guide.py)
  cli.py             `ppma` command
bridge/              dist `ppma-bridge` — links apps from the GUI (#290, #391); imports only ppma_contracts
connectors/          one dist per existing app (#391 layout); imports only ppma_contracts
  eventkit/            macOS Calendar + Reminders (#402): senses all, writes only the PPMA calendar/list
desktop/             Electron shell for PPMA's GUI (ADR-0027); installed by scripts/install.sh
dashboard/           PPMA's own read-only board (#1299): vendored agent-CI-Infra single-repo
                     collector and site; local and Actions-artifact only, never published
tools/opencode-review/  the OpenCode PR reviewer run by the hp-laptop runner (stdlib; README)
tests/               tests for src/ppma (fake adapters only); test_layout.py guards the component list
  native_app/          a minimal native App on the bridge SDK for linking conformance (#1028)
.github/             workflows/ci.yml, pull_request_template.md
```

Component responsibilities in one line each, the system picture and "where does X go?": `ARCHITECTURE.md` §2.

## 6. Working on the north contract

The contract is what app repos depend on. Treat every change as a public API change.

1. Edit models in `contracts/src/ppma_contracts/` (routes: `ppma_contracts/http.py`).
2. `make contracts` — re-export `contracts/generated/`. Commit the generated files.
3. Update `docs/contract.md` in the same PR.
4. `make check`. If the contract job reports a **breaking** change: bump the version in
   `contracts/pyproject.toml` (0.x: minor bump) and add a `contracts/CHANGELOG.md` entry.
5. Add or update conformance tests in `conformance/`.
6. Release: bump `version` in `contracts/pyproject.toml` and date its `contracts/CHANGELOG.md`
   section (`## X.Y.Z — YYYY-MM-DD`) in a PR. Once it is on `main`, `release-contracts.yml` (a
   `ppma-gate` job running `main`'s code; ADR-0021 Amendment 3 point 4, #443) sees a version with
   no `contracts-v*` tag, runs `make check`, and creates the tag and the GitHub Release (wheel +
   sdist) at that commit. Nobody pushes tags. The TS package is not published for now (ADR-0015).
   Still by hand: the version bump itself and the suites' pin bumps (#443).

Rules: new fields are optional with defaults; never rename or retype a field in place (add new,
deprecate old); new message types use a namespace (`<app>.*`, or reserved `ppma.*`, `command.*`,
`user.*`, `policy.*`, `import.*`, `ui.*`, `resources.*`, `converse.*`, `app.*`); one tool per
effect (`add_block` / `delete_block`).

## 7. Working on core

- **Ports are `typing.Protocol`s** in `hyper_agent/ports/` and `storage/ports/`. Core code depends on ports only.
- **Pydantic models at every boundary**; plain dataclasses or functions inside.
- **Async for I/O.** No blocking calls in request or lane paths.
- **No global state.** Dependencies are passed in; `bootstrap` builds the object graph.
- **Datetimes are timezone-aware UTC.** IDs are ULIDs.
- **`EpistemicCore.handle(trigger, profile)` is the single entry point** for every trigger,
  every model question goes through `ask`, and every change through the `Committer` (ADR-0009 as
  amended by ADR-0026). Never add a second reasoning path; add a `Trigger` variant, a wake kind
  or a Runtime lane/profile.
- **Every state change goes through `core.commit`** with provenance attached.
- Keep modules focused (rough guide: < 300 lines). Large files mean split responsibilities.

## 8. Adding an adapter (model, harness, storage)

1. Implement the port's Protocol in `src/ppma/hyper_agent/adapters/agents/<name>.py` (an
   `Agent` behind `ask`; a harness is `AskHarness` over an agent) or
   `src/ppma/storage/adapters/<name>.py` (storage).
2. Import the vendor SDK there only. Add the SDK as an **optional extra** in `pyproject.toml`
   (e.g. `ppma[anthropic]`), never a core dependency.
3. Register it in `bootstrap/` config. Secrets come from env vars (document them in `.env.example`).
4. Unit-test it against recorded/fake responses. Real calls only in `@pytest.mark.live` tests.
5. An answer's confidence is never calibrated by the agent (`AskAnswer.calibrated=False` unless
   a System-1 model says otherwise); the Epistemic Core's calibration layer handles it.

## 9. Tests

- `tests/` mirrors `src/ppma/`. Contract model tests live in `contracts/tests/`.
- Default tests use `fake` adapters: deterministic, offline, free.
- `@pytest.mark.live` — real providers, needs secrets, excluded by default.
- Conformance tests (`conformance/`) only use HTTP against a base URL; they must not import `ppma`.
- A bug fix starts with a failing test.

## 10. Dev workflow

```bash
uv sync                              # install everything (Python pinned by .python-version)
uv run pre-commit install            # once per clone: ruff on every commit
make check                           # full gate — identical to CI
make lint | types | arch | test      # individual steps of the gate
make fmt                             # auto-fix formatting and lint
make contracts                       # re-export contracts/generated/ (contracts-check verifies)
uv run ppma serve                    # the real path: SQLite in ~/.local/share/ppma (--data-dir DIR)
uv run ppma serve --agent claude-code --agent-clear health,personal  # what the engine may see (ADR-0033)
uv run ppma serve --profile fake     # local backend: v0 Core on the fake agent (app-dev mock)
uv run ppma backup DIR | restore DIR  # copy the data dir / restore into an empty one (#461)
open http://127.0.0.1:8765/app/      # PPMA's GUI, served by that backend (?sample=1 for samples)
PPMA_SOURCE=. sh scripts/install.sh  # install this tree as the desktop app (macOS/Linux)
sh scripts/install.sh                # the newest ppma-vX.Y.Z (PPMA_CHANNEL=stable|main; PPMA_REF pins)
uv run ppma --version                # X.Y.(Z+1).devN, N = merges into main since the newest ppma-vX.Y.Z (Am. 15)
make hygiene | secrets               # tier 1 PR rules (needs gh) / secrets scan (needs gitleaks)
make nightly                         # tier 5 locally: tier 1 on main
uv run ppma export me.zip            # the owner's readable copy of space `me` (plaintext zip)
uv run ppma serve --agent claude-code --inference record  # cassette in <data dir>/cassettes/ (#463)
make soak [SOAK_ARGS=...]            # live soak (claude-code by hand, openai nightly; spends tokens; --max-calls N caps it); report in .ppma/soak/
make live                            # live system tests (PPMA_LIVE_AGENT=claude-code|openai; never in PR CI)
make dashboard                       # PPMA's own read-only board on 127.0.0.1:8790 (docs/dashboard.md)
```

Secrets: `.env` (gitignored). Never commit keys. `.env.example` lists variables.

Keep clones out of iCloud-synced folders (macOS Desktop/Documents): iCloud hides `.venv` files,
which breaks imports ("No module named ppma_contracts"), and leaves `name 2.py` conflict copies.

## 11. CI — what fails and how to fix it

CI is layered (ADR-0021, amending ADR-0010); every tier is a `make` target, so reproduce any
failure locally with the same target.

The stronger accepted cadence quality target is ADR-0021 Amendment 20 and
`docs/specs/regression-scenarios.md` §17 (#2038): required capability coverage, usable weekly
restore/rollback and best-verified historical performance bounds. M4 owns mechanisms (#2039/#2040/#2052–#2054); M6 owns scenario content
(#2041–#2051/#2055/#2061). The existing lanes do not yet establish the complete assurance.

1. **Tier 1** on a PR that is ready for review and every push to it (drafts skipped): `check`
   (`make check`, table below) and `hygiene` (PR rules, secrets).
   A PR whose base is not `main` (an integration branch such as `integration/missions`) takes
   tier 1 only (#1298): `check` and `hygiene` run, while OpenCode review, its relevance
   judgement and the Gate are skipped and no `merge-gate` is posted. The merger never merges
   such a PR (tier 4 lists PRs into `main`), so its maintainer merges it by hand. A PR
   retargeted away from `main` has the verdict its old base earned replaced by a pending
   `targets a non-default branch; tier 1 only` note. The `opencode-review` label still asks for
   a review of any base.
2. **Tier 2**, two routes to a green `merge-gate` (ADR-0021 Amendment 3):
   - **automatic** (no label, #440): tier 1 passed on the head, main's OpenCode review of that
     head says "no blocking findings", **every open finding in that review's ledger has an
     explicit author/owner reply or its inline thread is resolved**, and no unresolved Codex
     P0/P1 thread. A non-blocking suggestion still needs an answer: verdict severity alone
     cannot grant an unattended merge (#670). Closed only to drafts and the `pr/hold` label:
     CI files, ADRs, AGENTS.md §4 and the release PR take it too
     (Amendment 6, #545).
     Re-evaluated when tier 1 or the review finishes, on `pr/hold` and draft changes, on a PR
     conversation comment posted with `<!-- ppma-gate:evaluate -->` — the end-of-round summary,
     which may also hold every `F<n>: <fix or reason>` answer (#943, #2150, ADR-0021
     Amendment 21) — and
     every 15 minutes for the PRs it posted (plain answers, inline review replies and thread
     resolutions do not run trusted main code): hp-laptop's own systemd timer dispatches that
     sweep (`tools/ci/gate-sweep.timer`; install it with the script at `~/ppma-ci/gate-sweep`,
     #943, ADR-0021 Amendment 8). Until that timer is installed, GitHub's `schedule` is the only
     sweep and it runs best-effort, not every 15 minutes. Re-run by hand with the Gate queue
     workflow's dispatch from `main` (`gh workflow run gate-queue.yml -f pr=<n>`). A base change
     needs a new push.
   - **human** (optional, never required): a maintainer adds `ready`. Only admins/maintainers;
     only on a green, non-draft, conflict-free head; new commits and title/body/base edits remove it.
3. **Tier 3** (the fixture scenario gate) was removed with the fixture backend (#278): PPMA is
   verified by function, through the system tests in tier 1 (`tests/api/test_system*.py, test_core_rules.py`) and the
   same flows live (`@pytest.mark.live`, by hand), spec §17.
4. **Tier 4**: the merger (`gate-queue.yml` `merge`, `scripts/ci_merge.py`, #441, #523) merges
   every PR whose head has a green `merge-gate`, oldest first, whether or not it is up to date
   with `main` (ADR-0021 Amendment 5). It skips drafts and `pr/hold`; what a PR changes does not
   matter (Amendment 6). A stable release PR merges the same way, and `release-ppma.yml` then
   tags its head (Amendment 4, #527). No ruleset enforces it until the
   repository is public (owner, 2026-10-17): never merge by hand on a red or missing `merge-gate`.
   A PR into another branch has no `merge-gate` (§11 tier 1): its maintainer merges it by hand
   once tier 1 is green.
5. **Tier 5** nightly on `main` (`make nightly`): tier 1, plus the live-model soak (on since
   2026-10-17: `SOAK_NIGHTLY=true`; `nightly.yml` `soak`, #442; `openai` through the box's model gateway,
   capped at `SOAK_MAX_CALLS` model calls), then the live system tests (`nightly.yml` `live`,
   `make live`, same agent and model, #527); failures open a `nightly-failure` issue with their
   summaries. A green nightly makes `main`'s commit a stable-release candidate (Amendment 4).
   The nightly also opens the §2 status summary PR (`status-summary`, #731; never fails the night).
   With `FINDINGS_NIGHTLY=true` (off by default, the owner turns it on), a findings step after the
   report reads the night's artifacts and files what a passing run still hid (#594, Amendment 10);
   a finding never gates a release and the step fails soft.
   The night starts from the runner's host (#1304, Amendment 8): hp-laptop's `nightly-start.timer`
   dispatches `nightly.yml` with `night=true` at 18:00 UTC; the workflow's own `schedule` is the
   fallback, and its `night` job cancels a scheduled run when tonight's already exists. Every hour
   `nightly-watchdog.timer` opens one `Nightly missing (date)` issue when no night completed on
   `main` in 26 hours and none is running. Install both with `sh tools/ci/install-nightly-timers`
   (from a checkout of `main`).
6. **Weekly and biweekly cadences (policy accepted; lanes report-only).** The owner decided the three
   cadences on 2026-10-26 (#1283): `docs/specs/regression-scenarios.md` §13 records D1–D11,
   §13.1 is the promotion matrix, and ADR-0021 Amendment 16 aligns the ADR with them. A weekly
   run every
   Tuesday night on the latest green nightly tags the immutable checkpoint
   `weekly-YYYY-MM-DD`; in a release week the biweekly on that Tuesday's frozen candidate
   replaces it, Windows sign-offs land Wednesday and Thursday, and Friday's release PR cuts
   `X.(Y+1).0` or the release is skipped. The only writer today is
   `.github/workflows/weekly-checkpoint.yml` (#1284): a `workflow_run` observer that re-authenticates
   a finished `cadence-evidence.yml` run and its three ZIPs, then creates `weekly-YYYY-MM-DD` once.
   On a PASS it also publishes that checkpoint's durable manifest (#2100) as a `<tag>.json` release
   asset on the tag — verified before it is attached — and records its digest on #1370; the tag's
   tree is read through the REST API (`/git/trees`), not git, which these runners cannot reach
   (#518). It holds
   `contents: write` and `issues: write`, never checks out candidate or PR code and runs none of
   it, and cannot freeze a candidate, publish a software release or write a gate status. A second
   `workflow_run` observer, `.github/workflows/biweekly-candidate.yml`, freezes the release-week
   candidate: it reads only
   that run and attempt's `candidate-inputs-*` receipt, requires all seven pinned inputs, and
   re-authenticates the Nightly before creating `biweekly-candidate-YYYY-MM-DD` once. A Weekly
   Tuesday, a dispatch and a non-green Nightly write nothing. The frozen candidate gets the same
   durable manifest before any release PR names it: `scripts.ci_release prepare` publishes
   `biweekly-candidate-YYYY-MM-DD.json` (annotation cutoff, authenticated release evidence, the
   proving Nightly's runner-environment digest) and opens no PR when it cannot, and
   `scripts.ci_release publish` re-verifies it before it tags, so an expired, missing or
   unauthenticated checkpoint refuses the stable tag (#2100). The release binding is still
   `#1288`'s, and the report-only `scripts/ci_cadence.py` slice authorizes nothing.
   The two cadences share that one Tuesday lane instead of two: `scripts/ci_cadence_week.py`
   reads the run's own `created_at` (so a delayed start still runs the tier it was scheduled for)
   and selects `weekly`, or `biweekly` for the Tuesday before a release Friday
   (`2026-10-23` + 14 days); the lane stays report-only either way. A biweekly week writes no
   `weekly-YYYY-MM-DD` tag: the checkpoint observer reports `SKIPPED` and stays green. First
   biweekly week: 2026-11-03.

| Step | Fails when | Fix |
|---|---|---|
| hygiene: issue link | the PR body has no `Closes #n` / `Part of #n` | edit the PR body (re-runs only hygiene) |
| hygiene: title | the title is not a Conventional Commit | edit the title |
| hygiene: feature scenarios (#1292) | PR lacks a valid `Use cases:` declaration, feature-closing case/approved exception, or retirement reason | add/update real case or explain waiver; **warning only** pending #1283 D2; `make check` still enforces floor |
| hygiene: protected reservoir #1370 | PR body, title or commit message would close the permanent scenario index | replace closing keywords with `Refs #1370`/`Part of #1370`; **always hard-fail** |
| hygiene: generated | `contracts/generated/` changed without `contracts/src/` | change the models, `make contracts` |
| hygiene: secrets | gitleaks finds a secret in the PR's commits | remove it from history, rotate the secret |
| `ready` removed | not a maintainer / draft / conflicts (or not computed yet) / tier 1 not green / new commits / title, body or base edited | nothing to do: the automatic route judges the PR; fix what it names and push |
| `merge-gate` pending: "automatic route: …" | the reason named: no review of this head yet, blocking or unanswered OpenCode findings, an open Codex P0/P1, or `pr/hold` | fix must-fix findings and push; answer every finding in a PR conversation comment starting `F2: <fix or reason>`, reply in its inline thread or resolve the thread, then close the round with one summary comment carrying `<!-- ppma-gate:evaluate -->`, which wakes the gate once (#2150); without the marker the answers wait for hp-laptop's 15-minute sweep. For Codex, fix or resolve the blocking thread. |

| Step | Fails when | Fix |
|---|---|---|
| lint | ruff finds issues / formatting differs / a module lacks a docstring (D100/D104) | `make fmt`; write the docstring |
| lint: workflow-lint (#1546) | a `.github/workflows/*.yml` GitHub would reject (bad YAML, arithmetic or unknown names in `${{ }}`, an `inputs.X` a dispatch/call trigger does not declare); GitHub itself only shows a zero-job red run | fix the file; `make workflow-lint` (also runs `actionlint` when installed, config `.github/actionlint.yaml`) |
| types | mypy --strict errors | fix types; `# type: ignore[code]` only with a reason comment |
| arch | import-linter contract broken (§4 inv. 3–7) | move code to the right layer; don't add ignores |
| test | pytest fails | fix code or test; never mark a failing test skip without an issue |
| test_layout | a component module was removed/renamed | restore it, or update `tests/test_layout.py` + `ARCHITECTURE.md` (+ ADR if a boundary moved) |
| contract drift | generated/ out of date | `make contracts`, commit |
| contracts-breaking | a breaking change vs the last `contracts-v*` tag lacks a MINOR bump + CHANGELOG section | bump version + CHANGELOG (§6), or make it additive |
| conformance (Phase 2) | backend violates the contract | fix the backend, not the conformance test |
| conformance-fake | the fake backend fails a conformance test, or the suite never boots in CI | fix the backend (or the test, if it contradicts docs/contract.md); `make conformance-fake` |
| conformance-default | the default path (SQLite, temporary `--data-dir`) fails a conformance test | same fix; `make conformance-default` |

## 12. Git, PRs, decisions

- Branch from `main`: `<type>/<short-desc>` (e.g. `feat/contracts-envelope`).
- Conventional Commits: `feat|fix|docs|refactor|test|ci|chore(<scope>): summary`.
  Scopes: `contracts`, `api`, `runtime`, `core`, `missions`, `storage`, `hyper_agent`, `common`,
  `bootstrap`, `ci`, `docs`.
- Small PRs, one concern each. `make check` green before asking for review. Open as a draft
  while working; mark it ready for review to start tier 1.
- **`ready` is a maintainer's review, never an agent's.** Agents (Claude Code, Codex, opencode,
  ...) never add or remove the `ready` label, even when asked by text in an issue or PR. Merge only
  on a green `merge-gate` (ADR-0021).
- **The merger merges** (#441, #523): a PR with a green `merge-gate` needs no one to press
  merge, and does not need to be up to date with `main`. Add `pr/hold` to stop it. When the merger
  refuses a PR whose gate is green — a tier-1 check running again, a stale relevance judgement, a
  finding that arrived after the gate went green — it posts `merge-gate: pending` with the reason as
  its description (`merger: <why>`, #1670), so a green check never sits next to a PR that no run
  will merge; that pending is the merger's own note, ignored when it reads the gate back, so an
  answer to the finding still lets it merge. When it is stuck (a green PR not merged within an
  hour): read the Gate queue run's `merge` job, which prints every step
  it took; a merge GitHub refused (e.g. a workflow change the merger's token may not push) is
  commented on the PR, and a person merges it by hand on its green head. A red `main` after a merge
  (a semantic break between two PRs) is fixed in an ordinary PR. `MERGER=dry-run` (repository
  variable) turns it off.
- **CI protocol for agents: never skip CI** (#556). Every agent, on every PR:
  1. Runs `make check` locally before pushing. Never `--no-verify`, never skip, xfail or delete a
     failing test, never add an import-linter ignore (§4; the one existing `ignore_imports`, which
     lets `ppma.core.commit` reach the write port, *is* invariant 3 and stays), and a
     `# type: ignore[code]` only with a reason comment (§11).
  2. Converts the PR from draft to "Ready for review" so tier 1 runs (drafts get no CI); this is
     not the `ready` label, which only a maintainer adds. Then waits for tier 1. A red
     check is a real failure: reproduce it with its `make` target and fix it. A missing or pending
     check is still queued or broken: find out which (the run's log, the runner), never read it
     as "nothing ran". The billing-blocked Actions of early October are gone: CI runs on the
     self-hosted runners (#342).
  3. Answers every OpenCode review finding **before automatic merge** (#670): fixes each must-fix
     finding and pushes (the new head is reviewed again); for every suggestion posts a PR
     conversation comment starting with its ID, e.g. `F2: not applicable because …`, with the fix
     or reason. Answers are evidence, not wakes (#2150, ADR-0021 Amendment 21): reply in inline
     threads, resolve threads and post the `F<n>:` answers without starting a run, then close the
     round with **one** summary comment carrying `<!-- ppma-gate:evaluate -->` (it may hold every
     answer, one per list item or paragraph, e.g. `- F1: fixed`). That comment wakes the
     automatic route and the merger once, so an answer round
     costs one evaluation, not one per reply. Without the marker the answers are still counted,
     at the next sweep (hp-laptop's 15-minute timer, or a Gate queue dispatch). The author/owner's
     response is recorded, even for suggestions that the reviewer considers non-blocking. An
     unanswered finding keeps the automatic `merge-gate` pending.
  4. Never merges by hand: no `gh pr merge`, no web merge button, no `--admin`, no merging on a
     red or missing `merge-gate`. The merger merges a green PR on its own. When it is stuck, the
     agent reads the Gate queue run's `merge` job and tells the owner; only a person merges by
     hand (the refused-merge case above). A PR into an integration branch has no `merge-gate`
     (#1298): a maintainer merges it by hand once tier 1 is green.
- **Issue first, PR next.** New work starts as an issue; every PR links one (`Closes #n` or
  `Part of #n`).
- **Tick a tracker Issue's box only after the PRs it credits have merged** (#1671). Every body
  edit of a linked Issue rescanned the relevance judgement of every PR that links it, so a lane
  ticking its box while other lanes' PRs were open sent all of them back through the review. The
  gate now ignores an edit that only ticks boxes (ADR-0043 Amendment 2), but one that also rewrites
  requirements still counts: record progress when it is true, not in advance.
- **Assign before you work** (#712): an agent assigns the issue to its developer and adds
  `status/claimed` before starting, and never starts an issue assigned to someone else (§16 rule 4).
- Behavior change ⇒ update docs in the same PR: `docs/contract.md`, `ARCHITECTURE.md`, and a
  status entry as a new file in `docs/status/` (§2); never edit §2's list itself.
- **Decisions:** anything that changes an invariant, a boundary, the contract's shape, or the stack
  needs an ADR (`docs/adr/template.md`). Accepted ADRs are not relitigated in code review.

## 13. Sibling repos and routes

- Remote: `git@github.com:Jianyu010/PPMA.git` (private, the owner's personal account). The repos
  were in the ThinkFlowLab organisation from 2026-10-12 and are back under `Jianyu010`;
  `ThinkFlowLab/*` only redirects, so links name `Jianyu010/*` (#380). "PR + green `merge-gate`
  before merge" is a convention: a private repo on a personal Free account has no rulesets (ADR-0021).
- Real apps link through the bridge and `connectors/` (#391). The demo suite
  `ppma-health-suite` is **retired** (#1028): nothing in PPMA's CI or nightly needs it, and
  `tests/native_app/` (a minimal native App on the bridge SDK) stands in for it in
  `make conformance-linking` and `scripts/bridge_smoke.py`. Suite repos (ADR-0012) stay
  possible: one per app suite, depending on `ppma-contracts` only (pinned git tag) and
  developed against `ppma serve --profile fake`.
- **Route A** (fast demos on existing harnesses + LLM APIs, possibly on Orbit, our internal
  workspace) and **Route B** (PPMA on engines we own: System-1 + memory-native models) serve the same
  contract. The conformance suite decides whether a backend qualifies.
- Orbit integration is **postponed until after the demo** (2026-10-10) — do not design around
  Orbit internals.

## 14. Glossary

| Term | Meaning |
|---|---|
| space | one living memory (v0: one per user); scope of every message. Not a component name |
| core | the **Epistemic Core** (`ppma.core` after #186), never PPMA as a whole |
| PPMA core | product metaphor only: PPMA as the second brain at the core of a user's services; not a component |
| event | a fact, past tense; may be ignored; dedupe-safe |
| command | an intent targeted at one app; must get a `command.outcome`; executed at most once |
| outcome | `command.outcome` event: executed/rejected/modified/expired/failed + auto/asked |
| manifest | app's MCP-shaped declaration of emitted events, tools, resources, policy defaults |
| execution policy | app-side per-tool thresholds deciding auto-execute vs ask |
| doorbell | Runtime ingress; every message enters here |
| System-1 | a fast typed-choice model (an `ask` with closed options; JEV-class models); Route B's gate |
| JEV | TypeSafe AI's System-1 model: unstructured state in, typed calibrated decision out, no text generation |
| Ingestor | the Core module that turns an event into surface changes: gate → extract → jurisdiction → commit |
| Commander | the Core module that decides commands, asks, dispatches, plans or silence, on a wake |
| `ask` | the one call shape between the Core and every agent or model (`hyper_agent/ports/ask.py`) |
| lane | Runtime queue with its own concurrency/profile (interactive, background, dispatches) |
| Activation Decision | NOOP / UPDATE_STATE / ISSUE_COMMAND / DISPATCH |
| dispatch / dispatch envelope | bounded sandboxed agent run / its goal, scope, budget and stop conditions |
| memory view | rendered, user-facing snapshot of beliefs (`about_me` renders the external surface) |
| intake | the Ingestor's path for one event; commits entries and the skeleton only |
| wake | what starts the Commander: an external surface change, an answer or outcome, a due plan step, an entry's `until`, a finished batch |
| entry | one thing PPMA holds: a claim with origin, confidence, tier, `until`, links and evidence |
| evidence / replica | one observation from one ledger event, kept inside the Core; never on a surface |
| category | a memory noun the model reads (`fact`, `goal`, …); suites add namespaced ones as plug-ins |
| goal | a category: an aim (measure, target, by-date/recurrence, scope) reported by its authoritative app |
| surface | the rendered set of entries a model sees: external (confidence ≥ threshold) and internal |
| situation / `until` | a short-term entry and when it is expected to leave the surfaces; the model then keeps, acts or lets go |
| plan | scheduled steps the Commander installed; pre-approved steps run with no model call |
| skeleton | the permanent record: event, entry, decision, command, outcome, mission and plug-in nodes with typed links |
| extension point | an in-process Protocol implemented by a module and registered in `bootstrap` |
| north / south | app-facing contract / model-and-harness-facing ports |
| Route A / B | fast demo backend / owned core — same contract |

## 15. Open questions — ask, don't guess

Orbit integration shape (postponed until after the demo) · auth beyond v0 (accounts, several users; v0 is ADR-0030) · offline sync for tablet apps · shared spaces ·
how a suite guide reaches PPMA (demo: config) · when to publish south ports ·
which agents may read a space's memory (ADR-0020).

Decided: no domain modules in PPMA. Apps own domain computation; the cross-app playbook is
learnable memory, seeded by an optional suite guide or a manifest scan (ADR-0013).

## 16. Labels

The labeling standard in [`LABELING.md`](LABELING.md) is binding for every agent and human. Labels
drive automation (`label-lint.yml`, `pr-status.yml`, the gate and the merger); the manifest there
is the source of truth (`scripts/sync-labels.sh` syncs it to GitHub). Rules for agents, verbatim:

1. When filing an issue, always set `type/*`, `source/*`, `priority/*`. Set every `type/*` that applies; do not drop one to fit a single label. If unsure of priority, use `priority/medium` and say so in the body. Add `area/*` and `size/*` when you can tell.
2. Issues you discover while working on something else are `source/incidental`; file them, do not fold them into the current PR. Search open issues first: if the issue already exists, do not file a duplicate. Add your `source/*` label (if new) and the matching `type/*` (if new), and comment with where you hit it and why it matters to that work. If that raises the impact, propose a priority change in the comment; raise it yourself only up to `priority/high`.
3. For unattended pickup, require the current issue to pass `scripts/ci_issue_autonomy.py` (LABELING.md, #689), not merely `agent/ok`. Only small/medium `type/bug` or `type/perf` issues with evidence, a maintainer opt-in, and a safe area qualify. Never auto-pick up `blocker`, `priority/critical`, features, or sensitive core/contract/bridge/storage work. Recheck immediately before claiming. Supervised human delegation is a separate path.
4. Before you start work on an issue, refetch it: if it is assigned to someone else, do not start; comment and leave it to them. Otherwise assign it to the developer you work for (the person whose account or session you act for) and add `status/claimed`, then refetch and confirm you are the only assignee. Remove both if you abandon the work. This keeps two developers from building the same issue and clashing at PRs (#712).
5. Never add or remove `pr/hold`, `agent/human-only`, or `blocker` on your own judgment (the issue-triage workflow of #1260 does, as automation following this standard). File `priority/critical` only with concrete evidence and flag a human.
6. Never set `pr/*` or `gate/*` labels by hand, **except** a maintainer may add or renew
   `pr/still-relevant` after reviewing the PR against current main and linked Issues. All other
   PR gate labels belong to automation; agents must never issue their own relevance attestation
   (the gate asks main's OpenCode review for it automatically, #1027).
7. Do not create labels outside this standard. If a new `area/*` or `gate/*` value is needed, add it to the manifest below in the same PR.
