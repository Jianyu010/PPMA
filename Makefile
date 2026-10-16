# `make check` is the full gate and is exactly what CI runs (ADR-0010).
# Every target runs through `uv run --locked`: same tool versions locally and in CI,
# and a stale uv.lock fails loudly instead of silently resolving something new.

RUN := uv run --locked

.DEFAULT_GOAL := check
.PHONY: check lint fmt types arch test hygiene secrets scenarios scenarios-bless nightly conformance-fake contracts contracts-check contracts-breaking conformance contracts-ts

check: lint types arch ci-integrity security coverage module-ut performance conformance-fake contracts-check contracts-breaking ## Full gate = CI

.PHONY: ci-integrity
ci-integrity: ## Validate executable CI structure and the single deployable ruleset
	$(RUN) python scripts/ci_integrity_gate.py

.PHONY: security
security: ## Bandit medium/high findings and scanner errors in all production packages
	$(RUN) python scripts/security_gate.py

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

test: ## Unit + integration tests with coverage, fake adapters only
	$(RUN) pytest --cov=ppma --cov=ppma_contracts --cov=scripts --cov-branch --cov-report=json:.data/ci/coverage.json --cov-report=xml:.data/ci/coverage.xml --cov-report=term:skip-covered

.PHONY: coverage performance live-e2e
coverage: test ## Validate fresh test evidence: line >=90%, branch >=85%
	$(RUN) python scripts/coverage_gate.py

performance: ## Offline API P95 <=100ms; 200 events plus warmup and bounded drain
	$(RUN) python -m scripts.performance_gate

.PHONY: module-ut issue-metrics quality-dashboard
module-ut: ## Explicit isolated UT catalogue, per-module ratchets and offline dashboard
	$(RUN) python -m scripts.module_ut
	$(RUN) python -m scripts.quality_dashboard

issue-metrics: ## Read-only online Issue collection, outside make check and PR CI
	$(RUN) python -m scripts.issue_metrics collect
	$(RUN) python -m scripts.issue_metrics report

quality-dashboard: module-ut issue-metrics ## Full local dashboard, including online Issue cohorts
	$(RUN) python -m scripts.quality_dashboard

live-e2e: ## Explicit external calls, never part of check or PR CI; missing config fails
	$(RUN) pytest tests/live -m live -q --tb=short --junitxml=.data/ci/live-e2e.xml

# ---- Layered CI beyond `make check` (ADR-0021). Tier 1 also runs `hygiene` and `secrets`;
# tier 3 (`scenarios`) runs when a maintainer adds `ready`; tier 5 (`nightly`) runs on main.
SUITE_DIR ?= ../ppma-health-suite
SUITE_MAIN_DIR ?= $(SUITE_DIR)-main
GOLDEN := $(CURDIR)/ci/golden/s1+s2.json

hygiene: ## Tier 1: PR rules for the current branch's PR (needs gh): linked issue, title, paths
	python3 scripts/ci_hygiene.py --from-gh

secrets: ## Tier 1: scan this branch's commits for secrets (needs gitleaks)
	gitleaks git --no-banner --redact --exit-code 1 --log-opts="--no-merges origin/main..HEAD"

scenarios: ## Tier 3: S1+S2 takes on --profile demo with the suite in SUITE_DIR, vs ci/golden [repeat=N]
	@expected=$$(tr -d '[:space:]' < ci/suite.ref); actual=$$(git -C "$(SUITE_DIR)" rev-parse HEAD 2>/dev/null); \
	if [ "$$expected" != "$$actual" ]; then \
		echo "scenarios: note: $(SUITE_DIR) is at $${actual:-?}, ci/suite.ref pins $$expected (CI uses the pin)"; fi
	$(MAKE) -C "$(SUITE_DIR)" scenarios PPMA_DIR="$(CURDIR)" GOLDEN="$(GOLDEN)" $(if $(repeat),repeat=$(repeat))

scenarios-bless: ## Re-record ci/golden from a take (an intended behaviour change: commit it)
	$(MAKE) -C "$(SUITE_DIR)" scenarios-bless PPMA_DIR="$(CURDIR)" GOLDEN="$(GOLDEN)"

nightly: check ## Tier 5 locally: make check, then takes with the pinned suite and suite main [repeat=N]
	@pin=$$(tr -d '[:space:]' < ci/suite.ref); at=$$(git -C "$(SUITE_DIR)" rev-parse HEAD 2>/dev/null); \
	test "$$pin" = "$$at" || { echo "nightly: SUITE_DIR=$(SUITE_DIR) is at $${at:-?}, not ci/suite.ref $$pin \
	(git -C $(SUITE_DIR) checkout $$pin; make install there)"; exit 1; }
	@test -d "$(SUITE_MAIN_DIR)" || { echo "nightly: SUITE_MAIN_DIR=$(SUITE_MAIN_DIR) is missing: a second suite \
	checkout at main (git -C $(SUITE_DIR) worktree add $(SUITE_MAIN_DIR) origin/main; make install there)"; exit 1; }
	$(MAKE) scenarios repeat=$(or $(repeat),2)
	$(MAKE) scenarios SUITE_DIR="$(SUITE_MAIN_DIR)" repeat=$(or $(repeat),2)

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
