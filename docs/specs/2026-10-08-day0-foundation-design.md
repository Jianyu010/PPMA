# Day-0 Foundation — Design Spec

- Date: 2026-10-08
- Status: Approved in discussion; pending written review
- Scope: the PPMA repo's foundations. Not app repos, not reasoning logic.

## 1. Goal

By the end of day 0 the PPMA repo:
1. documents the architecture and the north contract v0 well enough that any agent can work in it
   without the original conversation (`AGENTS.md`, `docs/architecture.md`, `docs/contract.md`, ADRs);
2. contains the north contract v0 as real, exported Pydantic models;
3. contains a code skeleton whose layer boundaries are enforced mechanically;
4. has a CI gate that is exactly `make check` and passes on a clean clone.

## 2. Decisions (all recorded as ADRs)

| Topic | Decision | ADR |
|---|---|---|
| Repo topology | Polyrepo; contracts published from this repo | 0001 |
| Stack | Python 3.12, uv, Pydantic v2, FastAPI | 0002 |
| Contract authoring | Pydantic-first; route table in contracts; exported OpenAPI/JSON Schema; generated TS SDK | 0003 |
| Contract shape | Events in, commands out; one envelope with `kind`; one ingestion path | 0004 |
| MCP | Two-sided MCP: MCP-shaped manifests, own durable event channel | 0005 |
| Execution policy | Apps apply per-tool thresholds; PPMA emits calibrated confidence and learns thresholds | 0006 |
| Provenance | Always internal; `rationale` + `decision_id` on the wire; `explain` on demand | 0007 |
| Engine independence | Capability ports; vendor SDKs only in adapters; import-linter enforced | 0008 |
| Reasoning core | One `Deliberation`; Runtime lanes own queueing | 0009 |
| CI | CI = `make check`; no live model calls in PR CI | 0010 |

Deferred (open): Orbit / Route-A binding, auth, offline sync, shared spaces, general silence
handling, domain-module location, publishing south ports.

## 3. Phases

### Phase 0 — Documentation (done in this session)
`AGENTS.md` (+ `CLAUDE.md` symlink), `README.md`, `docs/architecture.md`, `docs/contract.md`,
`docs/adr/0001–0010`, text extractions of vision docs in `docs/vision/*.md`, `.gitignore`,
local git repo.

### Phase 1 — Skeleton, contracts v0, CI

Split on 2026-10-09 so collaborators get a stable layout before contents land:
- **1a — Layout (done, branch `chore/repo-skeleton`):** items 1, 4 (docstrings only), 5, 6, 7, 8,
  plus the export pipeline of item 3 over an empty catalog, and contract module stubs.
- **1b — Contents (done 2026-10-09, PRs #2, #4–#6, #9, #13):** item 2 (models, routes, tests)
  and the port Protocols of item 4. Acceptance criteria verified.


1. **Workspace.** uv workspace: root package `ppma` (src layout) + members `contracts/`
   (`ppma-contracts`) and `conformance/` (`ppma-conformance`). `.python-version` = 3.12.
2. **Contracts v0.1.0** in `contracts/src/ppma_contracts/`:
   - `envelope.py` — `Message`, `Kind`, `Source`, `ResourceRef`; command-only field validation
     (commands require `target`, `confidence`, `rationale`, `decision_id`; events forbid
     command-only fields).
   - `standard.py` — payload models for reserved types in `docs/contract.md` §4.
   - `manifest.py` — `AppManifest`, `EventTypeDecl`, `ToolDecl` (with `effect`, `reversible`,
     `requires_confirmation`, `default_threshold`), `ResourceDecl`.
   - `memory.py`, `jobs.py`, `explain.py`, `converse.py` — snapshot/read models and converse frames.
   - `http.py` — declarative route table (method, path, request model, response model) for
     `docs/contract.md` §8.
   - `CHANGELOG.md`, version `0.1.0`.
   - Unit tests in `contracts/tests/` (validation rules, round-trip JSON).
3. **Export.** `make contracts` runs `contracts/scripts/export.py`: builds OpenAPI from the route
   table (FastAPI as a *dev-only* dependency of the export script) and JSON Schema per model into
   `contracts/generated/`. `make check` re-exports to a temp dir and fails on any diff.
4. **Core skeleton** in `src/ppma/`: `api`, `runtime`, `epistemic`, `agents`, `persistence`,
   `gateway`, `adapters/{models,harnesses,storage}`, `bootstrap.py`. Each package has a docstring
   stating its responsibility (from `docs/architecture.md`). Port `Protocol`s with signatures only:
   gateway `Decider`, `Extractor`, `Perceiver`, `Generator`, `Embedder`, `Harness`; persistence
   `EventLedger`, `StateStore`, `FileStore`, `Index`. No implementations yet.
5. **Boundaries.** import-linter contracts encoding AGENTS.md invariants 3–7, including a
   forbidden-module list of vendor SDKs outside `ppma.adapters`.
6. **Tooling.** ruff (lint + format), mypy --strict, pytest (with `live` marker excluded by
   default), pre-commit (ruff), `Makefile` targets `check`, `fmt`, `test`, `contracts`.
7. **CI.** `.github/workflows/ci.yml`: one job on `pull_request` and `push` to `main`;
   installs uv, `uv sync --frozen`, then one named step per `make` sub-target so failures are easy
   to locate; `concurrency` cancels superseded runs.
8. **Misc.** `.env.example` (empty variable list with comments), `README.md`.

**Acceptance criteria**
- Clean clone: `uv sync && make check` passes.
- Adding `import anthropic` anywhere in `ppma.runtime` makes `make check` fail (arch step).
- Adding `from ppma.persistence import …` in `ppma.agents` makes `make check` fail.
- Changing a contract model without `make contracts` makes `make check` fail (contract step).
- A command `Message` without `confidence` fails validation; an event with `confidence` fails.
- `AGENTS.md` §2 Status updated to reflect what now exists.

### Phase 2 — Running backend and release path (done 2026-10-09; plan `docs/plans/2026-10-09-phase2-fake-backend.md`)
Fake adapters for every port; in-memory storage; API implementing `/manifest`, `/messages`,
`/stream`; `ppma serve --profile fake`; conformance suite v0 run in CI; oasdiff breaking-change
gate against the last `contracts-v*` tag; TS SDK generation + `release-contracts.yml`; GitHub
remote, Dependabot. (Branch protection: deferred — not enforceable on a private GitHub Free
repo; "PR + green CI before merge" is a convention, AGENTS.md §2.)

## 4. Non-goals for day 0
Reasoning logic, real model/harness adapters, any app code, Orbit integration, auth.

## 5. Risks
- **Contract churn** across polyrepo is costly → keep v0 small; tolerant-reader rule; additive changes.
- **Calibration** (ADR-0006) is a research problem → v0 may ship coarse calibration; the contract
  guarantees semantics, the quality is a tracked metric.
- **Skeleton without behavior** can mislead agents into assuming features exist →
  AGENTS.md §2 Status is the single source for what exists.
