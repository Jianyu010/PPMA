# `make check` is the full gate and is exactly what CI runs (ADR-0010).
# Every target runs through `uv run --locked`: same tool versions locally and in CI,
# and a stale uv.lock fails loudly instead of silently resolving something new.

RUN := uv run --locked

.DEFAULT_GOAL := check
.PHONY: check lint fmt types arch test conformance-fake contracts contracts-check contracts-breaking conformance contracts-ts

check: lint types arch test conformance-fake contracts-check contracts-breaking ## Full gate = CI

lint: ## Lint + formatting check (ruff)
	$(RUN) ruff check .
	$(RUN) ruff format --check .

fmt: ## Auto-fix lint and formatting
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

types: ## Static types (mypy --strict)
	$(RUN) mypy

arch: ## Import boundaries (AGENTS.md §4 invariants 3-7, layer order)
	$(RUN) lint-imports

test: ## Unit + integration tests, fake adapters only
	$(RUN) pytest

contracts: ## Re-export contracts/generated/ from the Pydantic models
	$(RUN) python contracts/scripts/export.py

contracts-check: ## Fail if contracts/generated/ is stale
	$(RUN) python contracts/scripts/export.py --check

contracts-breaking: ## Fail if a breaking contract change is not released properly (ADR-0003)
	$(RUN) python contracts/scripts/breaking.py

contracts-ts: ## Generate the TS SDK types from openapi.json (not in make check)
	$(RUN) python contracts/scripts/sync_ts.py
	npm --prefix contracts/ts ci
	npm --prefix contracts/ts run build

conformance-fake: ## Phase 2: boot the fake backend and run the conformance suite against it
	$(RUN) python scripts/conformance_fake.py

conformance: ## Phase 2: run the conformance suite against PPMA_BASE_URL
	$(RUN) pytest --pyargs ppma_conformance.suite
