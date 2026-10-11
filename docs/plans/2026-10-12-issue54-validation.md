# Issue 54 integration validation

Validated on 2026-10-12 after incorporating core main `5d18287` and health-suite main
`e0e9280`. Core implementation is PR #70; preserving historical observation timestamps
in the suite is Jianyu010/ppma-health-suite#44.

## Automated gates

- Core `make check`: Ruff, strict mypy, eight import-boundary contracts, 792 tests,
  31 fake-backend conformance tests, generated-contract check (38 files), and no
  breaking changes against `contracts-v0.1.0`.
- Suite `make check PPMA_DIR=<contracts-v0.1.0 checkout>`: 447 tests, one live test
  deselected, lint/types, UI checks and the pinned-contract smoke check.
- Fixture tests cover author-readable selectors, ambiguous/missing matches,
  epoch-relative selectors and responses, a seven-day epoch shift, reference
  binding, and a complete authored request pack through the real API.
- Regression tests cover stale decisions, recovered scheduler timers, attention
  crossings, source authority, dispatch scope, cassette write cancellation,
  ignored questions, and completed monitoring windows.

## Combined S1/S2 rehearsal

Started one demo core and the six real suite app backends with fresh local databases,
registered their manifests, and played S1/S2 beats chronologically. History was
imported once after the initial clock rewind; all subsequent clock moves were
forward. No reset occurred between scenarios. The presenter lunch used the diet
photo-upload endpoint with its canned vision fixture. User answers went through
megaentrance; mail drafts were accepted through mail's confirmation endpoint.
World facts entered through app simulation endpoints, never as director-issued
PPMA commands.

All beat snapshots shared one ledger epoch. The final complete page held 2,000
entries: 627 events, 102 memory changes, 873 decisions, 248 timer observations,
61 commands, 61 outcomes and 28 dispatch status observations. Assertions verified:

- Actual diet/workout/health queries and free-slot queries precede recovery proposals.
- Conflicting recovery blocks are removed with two PPMA-owned block deletions.
- The weekend question offers Saturday and Sunday slots.
- Invitations preserve the user's Alex/Jordan order; Sam replaces the declined partner.
- Confirmed blocks split the selected slot at 15:30.
- Training reminders move from Warning to Info as attention decays.
- A completed, zero-episode monitoring window precedes retirement of the watch belief,
  normal monitoring, “All clear”, and removal of watch tags.
- Every command has a decision link and the explicit demo decision-fixture score 0.97.

## Scope and limitations

This validates the fixture-backed demo path, not production model quality or empirical
confidence learning. Domain fixtures live in adapters; intake, memory, surface,
scoped dispatch review and commit remain generic core machinery. Readable authored
fixtures are separate from request-hash cassettes; see `docs/fixtures.md` and
`examples/request-fixtures.json`. Relative times resolve against `--demo-epoch`.

The core permits one initial rewind before activity, which supports the suite's
single-run history-first setup in suite PR #43. This rehearsal manually synchronized
app clocks; that director PR is separate. SQLite scheduler recovery is tested, but
a new demo server process starts a fresh take, and command-expiry timers remain
in-memory. The public contract stays at v0.1.0; Warning/Info are notification titles,
not the separately accepted future `severity` contract field.
