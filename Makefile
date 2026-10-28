# `make check` is the full gate and is exactly what CI runs (ADR-0010).
# Every target runs through `uv run --locked`: same tool versions locally and in CI,
# and a stale uv.lock fails loudly instead of silently resolving something new.

# PPMA_UV_LOCK swaps the flag on a CI runner that installs from a package mirror, where `--locked`
# cannot match the lockfile's pypi.org URLs (the hp-laptop runners, #342): `--frozen` installs the
# same pinned versions but does not check that uv.lock is up to date.
PPMA_UV_LOCK ?= --locked
RUN := uv run $(PPMA_UV_LOCK)

.DEFAULT_GOAL := check
.PHONY: scenarios-check workflow-lint check lint fmt types arch test hygiene secrets nightly soak live live-model conformance-profiles conformance-fake conformance-default conformance-linking conformance-connectors contracts contracts-check contracts-breaking conformance contracts-ts review-tool-test dashboard dashboard-collect dashboard-backfill dashboard-test security-suppressions workflow-lint

check: lint types arch test review-tool-test dashboard-test conformance-profiles conformance-linking conformance-connectors contracts-check contracts-breaking security-suppressions ## Full gate = CI

scenarios-check: ## Offline scenario schema, fixtures, floor and nightly-budget checks (#1285)
	$(RUN) python -m tests.scenarios check

security-suppressions: ## Reject blanket nosec escapes in locked workspace source packages
	$(RUN) python scripts/ci_suppression_gate.py

# A workflow file GitHub cannot parse fails every push with a zero-job run and no log (#1546), so
# it fails here instead. actionlint runs too when it is on PATH (brew/go install; optional).
workflow-lint: ## Reject workflow files GitHub would refuse: YAML, expressions, inputs per trigger
	$(RUN) python scripts/ci_workflow_lint.py

lint: security-suppressions workflow-lint ## Lint + suppression and workflow-file checks + formatting (ruff)
	$(RUN) ruff check .
	$(RUN) ruff format --check .

fmt: ## Auto-fix lint and formatting
	$(RUN) ruff check --fix .
	$(RUN) ruff format .

types: ## Static types (mypy --strict)
	$(RUN) mypy

arch: ## Import boundaries (AGENTS.md §4 invariants 3-7, layer order)
	$(RUN) lint-imports

# Two workers is the count #814's self-hosted Linux runner trial measured (six green runs, same
# test-case fingerprint: wall -41.0%, CPU +3.3%, peak tree RSS 600.4 -> 742.6 MB). Only Linux gets
# it: no other platform was measured, and on Windows xdist's master does not observe the #660
# watchdog's os._exit(124), so a stalled test would hang instead of failing closed. Never auto.
XDIST_ARGS ?= $(if $(filter Linux,$(shell uname -s)),-n 2)

# Where a machine-readable JUnit report goes, when someone asks for one: CI sets it so the
# dashboard can read the run's verified case counts (#1837). A local `make test` leaves it empty
# and writes nothing extra, and the flag stays out of PYTEST_ADDOPTS so the check job's addopts
# remain the pinned tee-sys capture (ADR-0010).
PYTEST_JUNIT_XML ?=

test: scenarios-check ## Unit + integration tests, fake adapters only; the tested xdist count; emit 30 slowest
	$(RUN) pytest --durations=30 $(XDIST_ARGS) $(if $(PYTEST_JUNIT_XML),--junitxml=$(PYTEST_JUNIT_XML))

review-tool-test: ## Unit tests of the OpenCode PR reviewer (tools/opencode-review, stdlib only)
	cd tools/opencode-review && python3 -m unittest discover -q tests

# PPMA's own board (#1299), vendored from agent-CI-Infra/dashboard single-repo. It is private:
# collection needs GSB_ALLOW_PRIVATE=1 and only exports to loopback. dashboard/ keeps its own
# style, like tools/opencode-review, so it is out of ruff and mypy; its tests run here.
dashboard-collect: ## Collect PPMA's board into dashboard/dist (needs GITHUB_TOKEN or gh auth)
	GSB_ALLOW_PRIVATE=1 python3 dashboard/publish.py --repo Jianyu010/PPMA --output dashboard/dist --settings dashboard/board-config.ppma.json

dashboard: dashboard-collect ## Collect the board and serve it on 127.0.0.1:8790
	python3 dashboard/server.py

dashboard-backfill: ## Read the repo's whole history into dashboard/.cache/<owner>_<name>/history.json (once; later collections extend it)
	python3 dashboard/backfill.py --repo Jianyu010/PPMA --settings dashboard/board-config.ppma.json

dashboard-test: ## Unit tests of the vendored dashboard collector (stdlib only)
	cd dashboard && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -q tests

# ---- Layered CI beyond `make check` (ADR-0021, amended 2026-10-16). Tier 1 also runs `hygiene`
# and `secrets`; tier 5 (`nightly`) runs on main. The fixture scenario gate (tier 3) is gone (#278).

hygiene: ## Tier 1: PR rules for the current branch's PR (needs gh): linked issue, title, paths
	python3 scripts/ci_hygiene.py --from-gh

secrets: ## Tier 1: scan this branch's commits for secrets (needs gitleaks)
	gitleaks git --config .gitleaks.toml --no-banner --redact --exit-code 1 --log-opts="--no-merges origin/main..HEAD"

nightly: check ## Tier 5 locally: tier 1 on main (the soak and the live tests: `make soak`, `make live`)

# The live-model soak (#330): by hand, or nightly on hp-laptop once the owner turns it on
# (nightly.yml `soak`, #442; never in PR CI). It calls the model (claude-code by default), so it
# spends tokens; `--max-calls N` caps a night. SOAK_ARGS passes
# options, e.g. `make soak SOAK_ARGS="--agent-model claude-haiku-5-5"`; a failed night replays
# locally with `SOAK_ARGS="--inference replay --cassette .ppma/soak/<night>.cassette.json"`.
soak: ## Live soak: history + parallel operations, recorded; report in .ppma/soak/
	$(RUN) python -m tests.soak --synthetic $(SOAK_ARGS)

# The live-model suite (tests/live, #527, #1708): real-model inference with synthetic
# event/app fixtures. Not an external-app E2E receipt. Nightly invokes the legacy `make live`
# entry point; never run in PR CI. The live-app-e2e lane is separate and requires #988.
live: live-model ## Backward-compatible entry point for Nightly and release evidence

live-model: ## Synthetic events through a real model (spends model calls)
	$(RUN) pytest -m live tests/live -s

contracts: ## Re-export contracts/generated/ from the Pydantic models
	$(RUN) python contracts/scripts/export.py

contracts-check: ## Fail if contracts/generated/ is stale
	$(RUN) python contracts/scripts/export.py --check

contracts-breaking: ## Fail if a breaking contract change is not released properly (ADR-0003)
	$(RUN) python contracts/scripts/breaking.py $(BREAKING_ARGS)

contracts-ts: ## Generate the TS SDK types from openapi.json (not in make check)
	$(RUN) python contracts/scripts/sync_ts.py
	npm --prefix contracts/ts ci
	npm --prefix contracts/ts run build

conformance-profiles: ## Both isolated backends concurrently (two CPU-bounded profile groups)
	$(RUN) python scripts/ci_conformance_profiles.py --workers 2

conformance-fake: ## Phase 2: boot the fake backend and run the conformance suite, dev then strict auth
	$(RUN) python scripts/conformance_serve.py --auth dev
	$(RUN) python scripts/conformance_serve.py --auth strict

conformance-default: ## The same suite against the default path (SQLite) on a temporary --data-dir
	$(RUN) python scripts/conformance_serve.py --profile default --auth dev
	$(RUN) python scripts/conformance_serve.py --profile default --auth strict

conformance-linking: ## Offline connector link/status/unlink against isolated strict PPMA
	$(RUN) python scripts/conformance_linking.py

conformance-connectors: ## Calendar and read-only Gmail on offline HTTP upstreams
	$(RUN) python -m scripts.conformance_calendar

conformance: ## Phase 2: run the conformance suite against PPMA_BASE_URL
	$(RUN) pytest --pyargs ppma_conformance.suite
