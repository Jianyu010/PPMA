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

Add one entry at the top of this list for every change worth knowing, dated, with the issue:
`- YYYY-MM-DD — **What is now true (#n)**: …`. Never trim or reorder this list by hand. Every
night `scripts/ci_status_summary.py` (#731) folds the entries added since the last summary into
one **Since the last nightly** entry, through a PR, and moves them verbatim to
`docs/status-log.md`; the ten newest summaries stay here. Each entry describes what was true on
its date; `ARCHITECTURE.md`, the ADRs and the specs say what is true now.

- 2026-10-19 — **Who may take open work, in the app (#735, ADR-0039 point 7)**: *Link your
  apps* → an app's details show *Work in this app*: how PPMA appears there (`acts_as`: "PPMA acts
  as you" / "as its own account") and *Take open work* (teammate) or *Only what I hand over*
  (delegate), marked default or pinned. The page reads `GET /v0/spaces/me/holding` and pins with
  `PUT …/holding/{app}` as the owner; preview saves nothing. GUI only; no contract change.

- 2026-10-19 — **Feed, Notification Center and the question window stay in sync (#738,
  ADR-0038 Amendment 1 Proposed)**: the desktop app's feed watcher opens the question window for
  a new open feed question. The window's answer is posted to `/_local/feed/{id}/answer` as the
  owner (409: the feed answered first), and a question that stops being open in the feed closes
  its window. *Ask me later* keeps it open and opens the window again in 10 minutes. Connectors
  pass the command id to `/v1/notify` (`Asker.notify(..., ref=)`), and the watcher and the notices
  service share one claim per id, so a notice is shown once, whichever path comes first.

- 2026-10-19 — **Everything PPMA tells the user is in the feed; every question is asked in the
  inbox (#738, ADR-0038 Amendment 1 Proposed)**: the home feed lists every `ui.notify` and
  `ui.deliver_brief` PPMA issued to an app with a user once issued, whatever the app and its
  answer. `FeedItem` gains `app`, and `records.FEED_APPS` is gone. In space `me` the Core issues
  every `ui.ask` to `inbox` whatever target the model named, so the feed can take its answer.
  No contract change.

- 2026-10-19 — **Gmail's first import reads 30 days (#749)**: the full snapshot's list query
  adds `newer_than:30d` (connector option `window_days`, 1–3650), so linking Gmail no longer turns
  the whole mailbox into `gmail.message_received` events and model calls (#677). The history
  cursor is unchanged: mail added after the snapshot arrives through `history.list` whatever its
  date, and a resync after history expiry reads only the window. eventkit reads 30 days back;
  gcal still reads the whole calendar. FakeGmail honours `-in:` and `newer_than:Nd` against its
  own `now`. No contract change.

- 2026-10-19 — **A Google API left off says so (#741)**: a 403 `SERVICE_DISABLED` (or
  `accessNotConfigured`) from Gmail or Calendar raises `ServiceDisabledError`, whose text names
  the API and the Cloud project to enable it in (fixed text; only an allowlisted service and a
  numeric project id come from the response). A hosted connector's status now carries the safe
  reason of any `AuthorizationError` instead of always "needs renewed consent", which sent users
  to sign in again when only enabling the API could help. No contract change.

- 2026-10-19 — **No `ui.*` to an app that cannot show it (#738)**: three `ui.ask` to the `code`
  connector (`came_in: code`) came back `rejected` and the user never saw them: `code` handles
  only `ui.notify`. The manifest gains `ui_commands` (optional; absent means every `ui.*`), which
  the App SDK fills from the `ui.*` handlers the app registered. TOOLS lists it, and a `ui.*` the
  target does not list is unmet with a reason that names `inbox`; the decide framing says to send
  it there. Contracts: additive (`contracts/CHANGELOG.md` Unreleased).
- 2026-10-19 — **A Google rate limit is a throttle, not a sign-in (#747)**: Google answers its
  per-user rate limit with a 403 (`RATE_LIMIT_EXCEEDED`, `rateLimitExceeded`,
  `userRateLimitExceeded`) as well as a 429. `GoogleHTTP` now raises those as
  `ProviderError(429)`, so the link is `degraded` ("Google is rate-limiting this account") and
  backs off, instead of `disconnected` "needs renewed consent". A throttled Gmail page keeps the
  mail it read in order before the throttle. Before, it dropped the whole page and re-read the
  same burst every poll, so a first import stalled for good (the owner's stopped at 300
  messages). No contract change.
- 2026-10-18 — **The request box answers first from memory (#662, ADR-0040 accepted by the owner)**: each
  request is also asked as a converse turn (interactive lane, no ingest lock, one model call over
  the external surface, a framing for the box), and the reply lands as an `answer` item under it
  with *Why?* (the converse decision, now with `cost` and `model` refs). The `user.request` is
  recorded and acted on as before; rule 2's Core notice to the inbox is gone (the answer is it).
  ☰ *Work at hand* lists requests PPMA is still taking in; a request no intake took in turns
  `failed`. The receipt's progress reads the event's skeleton node and the pending wakes instead
  of every decision, and a request posted during a feed read is no longer lost to that window's
  cache (#720 review). Also lands #720's second commit, which missed its merge: an import's close
  lets a waiting user in between chunks. No contract change.

- 2026-10-19 — **Who holds the work (ADR-0039 accepted, owner; #718)**: apps report who holds a
  piece of their work (`app.holder`: `user`, `ppma`, `other`, `none`, `unknown`; `hard` or
  `soft`), tools may be tagged `holding: claim | release`, and a manifest says how PPMA appears
  (`acts_as`). Contract part (#732) is additive; the Core's rule 15, claims and the `take_open`
  policy (#733), the `code` connector (#734) and the GUI (#735) follow. PPMA's self-set tasks
  bind no holder and stay ungated.
- 2026-10-19 — **Rule 15: PPMA does not do work someone else holds (#733, ADR-0039)**: an
  `app.holder` report sets the holder record (`Entry.hold`) of the source app's `commitment`
  for that `work` URI with no model call (`core/ingestor/holding.py`; only the Core or the
  entry's own app sets it; `work` identifies a commitment alone). A report caused by PPMA's claim
  reads as `ppma`, a released claim's does not. The Commander (`core/commander/holding.py`)
  withholds an effect bound to work the user or someone else holds (`holder_hold` basis ref, no
  notice), asks once about a user's soft hold, and claims open or handed-over work first through
  the app's `holding: claim` tool, holding the effect until the claim's outcome; no claim tool:
  an internal claim and a notice. A failed or cancelled dispatch releases its work. Owner-only
  `GET /v0/spaces/{space}/holding` and `PUT …/holding/{app}` read and pin `take_open` (teammate
  by default, delegate when pinned off); contract additive (Unreleased). Self-set work that binds
  no held commitment is not checked. The decide framing says to bind held work in `about`, so a
  cassette recorded before misses.
- 2026-10-19 — **The code connector reports holders and claims issues (#734, ADR-0039)**:
  after each poll `connectors/code` sends an `app.holder` per open watched issue or PR on change
  (assignee, a PR's author or an open PR that closes it, `status/claimed`, a local branch named
  for it or the user's comment in the last 24 h as `soft`, `agent/ok` as `offered`, closed), with
  PPMA's claim command as `causation_id` on the holds its claims made. Its first public writes:
  `code.claim_issue` (`holding: claim`, 0.8; a marked comment + `status/claimed` with the user's
  token, or self-assignment with PPMA's own account; the earliest claim wins, a lost one is undone
  and fails) and `code.release_claim` (`holding: release`). `--set-acting-token` gives
  `acts_as: own_account`. No contract change.

- 2026-10-18 — **Since the last nightly** (38 changes, in `docs/status-log.md`): Stable releases
  (ADR-0021 Amendment 4): `ppma-vX.Y.Z` every other Friday from 2026-10-23 through
  `release-ppma.yml`, proved by a green nightly (soak and `make live`) and an upgrade test;
  `install.sh` installs stable by default (`PPMA_CHANNEL=main` for rolling), and an update runs the
  new version's installer. No gate needs `ready` (Amendment 6); `LABELING.md` is the label standard,
  new issues are labelled automatically, and the `ppma-gate` hook is `tools/ci/gate-job-started`.
  Connectors are added from the GUI, downloaded signed, and connect Google accounts from the GUI
  through the system proxy; standalone connectors (`eventkit`, `code`) install as their own tools
  and start at login (ADR-0037); `notify` is retired. The PPMA app is the `inbox` app: home feed,
  request box (`POST /_local/requests`), desktop notifications and question windows (ADR-0038);
  `ui.*` to `inbox` needs no flow clearance. Also: times in the user's timezone, intake reads an
  event's own pictures first (ADR-0036), a question answered, dismissed or left silent is not asked
  again, the user's newer word supersedes the older, a mission completes on its deliverable, CLI
  agents get the system proxy and never inherit a host Claude Code session.

- 2026-10-17 — **Since the last nightly** (56 changes, in `docs/status-log.md`): One real default
  path (#113, ADR-0031): `ppma serve` keeps everything in SQLite under `~/.local/share/ppma`,
  restarts model-free (missed steps and expiries caught up, imports and dispatches resumed), and
  observation is loopback, owner-only `/_local/*` (`ledger`, `status`, `settle`); `--profile fake`
  stays the mock. Auth v0 (#332): an owner token and app tokens bound to their app (contracts
  0.4.0); agent processes run sandboxed and cannot read the token or the data dir. Engines: one
  retry level (`CallPolicyAgent`), trust levels and clearances (`--agent-trust`, `--agent-clear`),
  flow policy rule 13 with sensitivity labels (ADR-0033), unplaced responses rule 12 (ADR-0032),
  pictures attached and described, decisions name the agent that answered. Missions run as sandboxed
  Claude Code processes with file tools. Data at rest (ADR-0035): automatic backup, `ppma
  backup|restore|export`, cassettes in the data dir. GUI: engines, Privacy, Backup and export, file
  import. First connector: `connectors/eventkit`. CI runs on hp-laptop's `ppma-ci` and `ppma-gate`
  runners without git fetches; the merger merges green PRs whether or not they are up to date
  (ADR-0021 Amendments 3 and 5); contracts release from `main`; the nightly soak is on.

- 2026-10-16 — **Since the last nightly** (18 changes, in `docs/status-log.md`): One Epistemic Core
  (#278; ADR-0025 and ADR-0026 accepted, superseding ADR-0016–0019 and 0022): entries and surfaces,
  the Ingestor, the Commander, plans and missions, every model question through `ask` or the
  `Harness`. The legacy pipeline, memory kernel, six model ports and fixture adapters are gone;
  `--inference` is `live|record|replay`, and answers read `record:<agent>` or `replay:<agent>`.
  Names: `EpistemicCore` in `core/facade/`, `bootstrap/wiring.py`, system tests in
  `tests/api/test_system*.py`; every task comes from `hyper_agent/ports/tasks.py`. A dispatch waits
  for its decision's queries (#252). ADR-0028 (HyperAgent), 0029 (Missions) and 0030 (auth v0)
  accepted; contracts 0.3.0 released. The scenario gate is gone; `make soak` is the live-model soak
  (#330). PPMA serves its GUI at `/app/`, with the Electron shell in `desktop/` and
  `scripts/install.sh` (ADR-0027).

- 2026-10-15 — **Since the last nightly** (1 change, in `docs/status-log.md`): A failed dispatch
  keeps bounded diagnostics on its record: harness report, evidence, worker log and verdict.

- 2026-10-14 — **Since the last nightly** (2 changes, in `docs/status-log.md`): Enum values are
  extensible (ADR-0024): an unknown value reads as the enum's documented fallback, so adding a value
  is additive and `breaking.py` reports it as info. A demo drain barrier was added (gone with the
  demo since #113).

- 2026-10-13 — **Since the last nightly** (16 changes, in `docs/status-log.md`): Real models behind
  one OpenAI-compatible adapter (ADR-0022; the client is now
  `hyper_agent/adapters/agents/llm_client.py`) with record/replay cassettes: the model proposes, the
  Core gates, calibrates and commits. Still true from this day: a transient engine failure is
  retried and a permanent one is recorded (`ppma.trigger_failed`, a NOOP decision);
  `StatementOrigin.app` marks a record its owning app reported and is set only from a verified app,
  never by a model; the Core itself pins a `user.correction` and acknowledges a `user.request`;
  commands record the memory they relied on. Layered CI drafted (ADR-0021). The package layout
  follows the component map (ADR-0023): `api/`, `runtime/`, `core/`, `missions/`, `storage/`,
  `hyper_agent/`, `common/`, `bootstrap/`; `ARCHITECTURE.md` §2 has the system map.

- 2026-10-12 — **Since the last nightly** (3 changes, in `docs/status-log.md`): The fixture-backed
  health demo profile (#54) was built: SQLite stores, committed timers with restart reconciliation,
  deterministic takes. The demo profile and its fixtures are gone since #278 and #113; the SQLite
  stores and committed timers remain.

- 2026-10-11 — **Since the last nightly** (3 changes, in `docs/status-log.md`): ADR-0016–0020
  accepted (memory items and surface, intake split from action, chat through agents that use PPMA's
  memory), and `ui.notify.severity` added to the contract. ADR-0016–0019 were superseded by ADR-0025
  and ADR-0026 on 2026-10-16.

- 2026-10-10 — **Since the last nightly** (1 change, in `docs/status-log.md`): `ARCHITECTURE.md`
  moved to the repository root as the maintained architecture document.

- 2026-10-09 — **Since the last nightly** (5 changes, in `docs/status-log.md`): North contract v0
  exists as Pydantic models with exported OpenAPI and JSON Schemas in `contracts/`, released as
  `contracts-vX.Y.Z` tags; `ppma serve --profile fake` serves it through API → Runtime → Epistemic
  Core → commit, and `make check` runs the conformance suite against it. Silence (ADR-0011): every
  command carries `expires_at`, and app silence is recorded as `no_outcome`; ingress rules run
  before anything is recorded. Boundaries: one repo per app suite (ADR-0012), apps are domain
  specialists and the playbook is memory (ADR-0013), "job" is "dispatch" (ADR-0014).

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
tools/opencode-review/  the OpenCode PR reviewer run by the hp-laptop runner (stdlib; README)
tests/               tests for src/ppma (fake adapters only); test_layout.py guards the component list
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
sh scripts/install.sh                # the newest ppma-v* tag (PPMA_CHANNEL=main: rolling; PPMA_REF pins)
make hygiene | secrets               # tier 1 PR rules (needs gh) / secrets scan (needs gitleaks)
make nightly                         # tier 5 locally: tier 1 on main
uv run ppma export me.zip            # the owner's readable copy of space `me` (plaintext zip)
uv run ppma serve --agent claude-code --inference record  # cassette in <data dir>/cassettes/ (#463)
make soak [SOAK_ARGS=...]            # live soak (claude-code by hand, openai nightly; spends tokens; --max-calls N caps it); report in .ppma/soak/
make live                            # live system tests (PPMA_LIVE_AGENT=claude-code|openai; never in PR CI)
```

Secrets: `.env` (gitignored). Never commit keys. `.env.example` lists variables.

Keep clones out of iCloud-synced folders (macOS Desktop/Documents): iCloud hides `.venv` files,
which breaks imports ("No module named ppma_contracts"), and leaves `name 2.py` conflict copies.

## 11. CI — what fails and how to fix it

CI is layered (ADR-0021, amending ADR-0010); every tier is a `make` target, so reproduce any
failure locally with the same target.

1. **Tier 1** on a PR that is ready for review and every push to it (drafts skipped): `check`
   (`make check`, table below) and `hygiene` (PR rules, secrets).
2. **Tier 2**, two routes to a green `merge-gate` (ADR-0021 Amendment 3):
   - **automatic** (no label, #440): tier 1 passed on the head, main's OpenCode review of that
     head says "no blocking findings", and no unresolved Codex P0/P1 thread. Closed only to
     drafts and the `pr/hold` label: CI files, ADRs, AGENTS.md §4 and the release PR take it too
     (Amendment 6, #545).
     Re-evaluated when tier 1 or the review finishes, on `pr/hold` and draft changes, and every 15
     minutes for the PRs it posted (late Codex threads); re-run by hand with the Gate queue
     workflow's dispatch from `main` (`gh workflow run gate-queue.yml -f pr=<n>`). A base change needs a new push.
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
5. **Tier 5** nightly on `main` (`make nightly`): tier 1, plus the live-model soak (on since
   2026-10-17: `SOAK_NIGHTLY=true`; `nightly.yml` `soak`, #442; `openai` through the box's model gateway,
   capped at `SOAK_MAX_CALLS` model calls), then the live system tests (`nightly.yml` `live`,
   `make live`, same agent and model, #527); failures open a `nightly-failure` issue with their
   summaries. A green nightly makes `main`'s commit a stable-release candidate (Amendment 4).
   The nightly also opens the §2 status summary PR (`status-summary`, #731; never fails the night).

| Step | Fails when | Fix |
|---|---|---|
| hygiene: issue link | the PR body has no `Closes #n` / `Part of #n` | edit the PR body (re-runs only hygiene) |
| hygiene: title | the title is not a Conventional Commit | edit the title |
| hygiene: generated | `contracts/generated/` changed without `contracts/src/` | change the models, `make contracts` |
| hygiene: secrets | gitleaks finds a secret in the PR's commits | remove it from history, rotate the secret |
| `ready` removed | not a maintainer / draft / conflicts (or not computed yet) / tier 1 not green / new commits / title, body or base edited | nothing to do: the automatic route judges the PR; fix what it names and push |
| `merge-gate` pending: "automatic route: …" | the reason named: no review of this head yet, blocking review findings, an open Codex P0/P1, or `pr/hold` | fix it and push (a new head is reviewed again), or fix or resolve the Codex thread |

| Step | Fails when | Fix |
|---|---|---|
| lint | ruff finds issues / formatting differs / a module lacks a docstring (D100/D104) | `make fmt`; write the docstring |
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
  merge, and does not need to be up to date with `main`. Add `pr/hold` to stop it. When it is stuck (a
  green PR not merged within an hour): read the Gate queue run's `merge` job, which prints every step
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
  3. Answers every OpenCode review finding on the PR: fixes each must-fix finding and pushes (the
     new head is reviewed again), replies to each suggestion with the fix or the reason not to.
  4. Never merges by hand: no `gh pr merge`, no web merge button, no `--admin`, no merging on a
     red or missing `merge-gate`. The merger merges a green PR on its own. When it is stuck, the
     agent reads the Gate queue run's `merge` job and tells the owner; only a person merges by
     hand (the refused-merge case above).
- **Issue first, PR next.** New work starts as an issue; every PR links one (`Closes #n` or
  `Part of #n`).
- **Assign before you work** (#712): an agent assigns the issue to its developer and adds
  `status/claimed` before starting, and never starts an issue assigned to someone else (§16 rule 4).
- Behavior change ⇒ update docs in the same PR: `docs/contract.md`, `ARCHITECTURE.md`,
  §2 Status here.
- **Decisions:** anything that changes an invariant, a boundary, the contract's shape, or the stack
  needs an ADR (`docs/adr/template.md`). Accepted ADRs are not relitigated in code review.

## 13. Sibling repos and routes

- Remote: `git@github.com:Jianyu010/PPMA.git` (private, the owner's personal account). The repos
  were in the ThinkFlowLab organisation from 2026-10-12 and are back under `Jianyu010`;
  `ThinkFlowLab/*` only redirects, so links name `Jianyu010/*` (#380). "PR + green `merge-gate`
  before merge" is a convention: a private repo on a personal Free account has no rulesets (ADR-0021).
- Suite repos (ADR-0012), one per app suite, each app in `apps/<app>/`, no app aware of another:
  - `ppma-health-suite` (`git@github.com:Jianyu010/ppma-health-suite.git`) — first, for the
    Route A demo: calendar, diet, workout, health, mail, plus the mega-entrance (`shell/` + the `megaentrance` app; optional unified UI).
  - Future suites: `education` (Notes + Calendar; later Review Coach, ExplorePal, Opportunity
    Radar) and `research`.
  Suites depend on `ppma-contracts` only (pinned git tag) and develop against
  `ppma serve --profile fake`.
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
5. Never add or remove `pr/hold`, `agent/human-only`, or `blocker` on your own judgment. File `priority/critical` only with concrete evidence and flag a human.
6. Never set `pr/*` or `gate/*` labels by hand; they belong to automation.
7. Do not create labels outside this standard. If a new `area/*` or `gate/*` value is needed, add it to the manifest below in the same PR.
