# ADR-0010: CI runs `make check` and nothing else

- Status: Accepted; amended by ADR-0021 (Proposed) — `make check` stays tier 1 of a layered CI
- Date: 2026-10-08

## Context
CI is painful when it runs things developers cannot run locally, or runs them differently.

## Decision
- `make check` is the full gate: ruff (lint+format), mypy --strict, import-linter, pytest,
  contract export drift check, contract breaking-change check, conformance against
  `ppma serve --profile fake`. CI invokes the same targets.
- Versions pinned: `.python-version`, `uv.lock`; tool versions pinned in `pyproject.toml`.
- Pre-commit runs the fast subset (ruff) on commit.
- No real model calls in PR CI. Tests needing real models are marked `@pytest.mark.live` and
  run only via manual/nightly workflow with repository secrets.
- `main` is protected: PR required, CI green required.

## Consequences
- If `make check` passes locally, CI passes. A CI-only failure is a bug in the CI setup.
