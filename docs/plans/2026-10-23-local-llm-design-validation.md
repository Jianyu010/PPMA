# Local LLM design handoff: validation record

Date: 2026-10-23 (Asia/Shanghai). Part of #773.

This change adds design documentation and an editable Mermaid flow. It does not implement
local/hybrid inference. The 72 acceptance cases in the handoff are planned cases, not 72 newly
implemented tests.

## Source and scope

- Inspected `origin/main`: `5c80169ee94a17a131b79433bcbc0ca4cbc8ea1f`.
- At the initial fetch, `origin/independent_feature/local_llm` pointed to the same commit.
- GitHub's main-ref API independently returned that SHA.
- Issue #773, related issue states, and #165's implementation-limitation comments were read.
- Work is isolated from the dirty Missions checkout in a separate worktree. Product source,
  ADRs, dependencies, CI workflows, issue assignments, and main were not changed by this design.

## Document validation

- All 25 numbered sections and 72 unique acceptance IDs checked.
- Twenty pinned repository source paths and the listed existing regression paths checked.
- Desktop handoff and branch copy match; inline Mermaid and standalone source match.
- Mermaid rendered successfully: 13 nodes, 8 edge labels; no node/label overlaps detected.
- The rendered flow was inspected visually.
- Routing/quality ownership was checked against ADR-0028. Privacy, calibration, Worker
  partitioning, and retry limits retain the existing ADR boundaries.

## Existing-code checks actually executed

`uv sync --locked` succeeded. `make check` was run against the source above plus documentation:

| Check | Result |
|---|---|
| suppression gate / Ruff / format | passed; 1,088 Python files formatted |
| strict mypy | passed; 889 source files |
| import architecture | 16 contracts kept, 0 broken |
| pytest | **5,891 passed, 11 skipped, 7 deselected**, 7 warnings; 281.21 seconds |
| review-tool unit tests | 85 tests passed |
| conformance fake/dev | 49 passed, 11 skipped |
| conformance fake/strict | 8 passed, 52 skipped |
| conformance default/dev | 49 passed, 11 skipped |
| conformance default/strict | 8 passed, 52 skipped |
| linking / calendar conformance | 2 passed / 2 passed |
| generated contracts | current; 67 files |
| contracts-breaking, first invocation | could not run: oasdiff missing from the host PATH |

The initial `make check` command therefore exited 2, not 0. A task-local oasdiff v1.33.0
Darwin release was then downloaded and verified against the release asset's SHA-256:
`2a479337c15afdcbf0b1e89c0b4d0cf0176472dbc11483358fed1f831d1e46c5`.
With only that tool directory added to the command's PATH, `make contracts-breaking` passed:
**no breaking changes vs contracts-v0.6.0**. No unrelated source or test was changed to obtain
that result. The initial run and failed target are retained as evidence rather than rewritten
as a green first run.

## Final full run after synchronizing main

During delivery, main advanced to `a6f7211b68dc4958e47d68e3630aae6e073f66c2` (#1075,
CI evidence/redaction and soak changes). It was merged into the feature without conflicts,
preserving both main history and the design commit. The model/ask/engine and cited ADR paths
are unchanged between the original analysis baseline and this main update.

With verified oasdiff supplied in a task-local PATH, a **new full `make check` passed, exit 0**:

- Started: 2026-10-23 18:21:18 +08:00; completed: 18:27:09 +08:00.
- Source merge commit: `f7aa76b6e9135c469af124bc3eee8645a7e1c196` (contains the main update).
- Pytest: **5,929 passed, 11 skipped, 7 deselected**, 7 warnings, 273.95 seconds.
- Lint, formatting, strict types, all 16 import contracts, review-tool tests, all four
  conformance profiles, linking/calendar conformance, generated contracts and breaking-change
  checks passed. No breaking north-contract changes vs `contracts-v0.6.0`.
- Subsequent handoff/validation edits are Markdown only; no tested product Python, dependency,
  contract or workflow file was edited by this feature.

Tests used the repository's normal non-live selection. No real local LLM, GPU, cloud inference,
or quality evaluation was run for this feature. These results establish the existing-code
baseline; they do not certify a proposed router implementation or its accuracy/cost benefit.

## Branch delivery contract

Only `independent_feature/local_llm` receives this documentation. The final remote-ref and
main-ancestry check is recorded in the local delivery manifest after push. No main PR,
auto-merge, model installation, or unattended branch-sync schedule is created here.
Subsequent development must refetch main and follow the handoff's merge/check/push procedure.

Local evidence directory: `/Users/edge/Desktop/PPMA/artifacts/local-llm-handoff-2026-10-23/`.
It contains the issue snapshots, source baseline, full check logs, diagram and document
validation, and the final delivery manifest.
