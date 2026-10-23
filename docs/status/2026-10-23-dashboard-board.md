- 2026-10-23 — **PPMA has a read-only board of its own (#1299)**: `dashboard/` vendors the
  `agent-CI-Infra/dashboard` single-repo template (collector, static site, unit tests) and maps
  PPMA's `CI`, `Gate`, `Gate queue`, `Nightly`, `Release PPMA` and `Release contracts` workflows to
  its lanes. Because the repository is private, collection requires `GSB_ALLOW_PRIVATE=1` and never
  publishes: `make dashboard` serves it on loopback, and the new read-only `Dashboard` workflow
  uploads `dashboard/dist` as a run artifact. `make dashboard-test` joins `make check`; the
  vendored tree keeps its own style and is excluded from ruff and mypy. The gate card stays empty
  until PPMA emits `ci-gates-reports`. See `docs/dashboard.md`.
