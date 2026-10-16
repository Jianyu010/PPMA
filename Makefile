# `make check` is the full gate and is exactly what CI runs (ADR-0010).
# Every target runs through `uv run --locked`: same tool versions locally and in CI,
# and a stale uv.lock fails loudly instead of silently resolving something new.

RUN := uv run --locked

.DEFAULT_GOAL := check
.PHONY: check lint fmt types arch test hygiene secrets nightly replay-system record-system conformance-fake contracts contracts-check contracts-breaking conformance contracts-ts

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

# ---- Layered CI beyond `make check` (ADR-0021, amended 2026-10-16). Tier 1 also runs `hygiene`
# and `secrets`; tier 5 (`nightly`) runs on main: tier 1 plus the recorded system flows replayed
# with no model call (#324). The fixture scenario gate (tier 3) is gone (#278).

hygiene: ## Tier 1: PR rules for the current branch's PR (needs gh): linked issue, title, paths
	python3 scripts/ci_hygiene.py --from-gh

secrets: ## Tier 1: scan this branch's commits for secrets (needs gitleaks)
	gitleaks git --no-banner --redact --exit-code 1 --log-opts="--no-merges origin/main..HEAD"

nightly: check replay-system ## Tier 5 locally: tier 1 + the replayed system flows

replay-system: ## Tier 5: replay ci/cassettes/system.json through the system flows (no model call)
	$(RUN) pytest -m replay tests/replay -s

record-system: ## Re-record ci/cassettes/system.json live (claude CLI; costs tokens; maintainers)
	PPMA_RECORD_SYSTEM=1 $(RUN) pytest -m live tests/replay -s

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
