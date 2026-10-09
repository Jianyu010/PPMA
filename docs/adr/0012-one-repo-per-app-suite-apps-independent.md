# ADR-0012: One repo per app suite; apps in a suite are independent

- Status: Accepted
- Date: 2026-10-09
- Refines: ADR-0001 (does not supersede it)

## Context
ADR-0001 put apps in "separate repos" without saying how many. The first Route A demo (health
bundle) has six apps: calendar, diet, workout, health, mail, and an Orbit bridge or hub. One repo
per app would mean six CI setups, six contract pins and six PRs for every manifest change, all
built by a small team in a week. One repo for everything would let apps import each other, and
cross-app coupling is exactly what PPMA exists to replace: PPMA, not the apps, links a meal photo
to calendar runs.

## Decision
- **One repo per app suite.** A suite is a set of apps shipped together for one domain:
  `ppma-health-suite` (first), later `education` and `research`. Each app lives in its own
  directory (`apps/<app>/`).
- **Apps in a suite are fully independent.** An app never imports, calls, names or reads the
  state of another app, even in the same repo. Each app has only its manifest, its event POST, its
  command channel (`/stream?app=<app>`) and its outcome reports. Only PPMA knows which apps are
  plugged in and propagates between them.
- Shared code inside a suite is limited to generic plumbing that names no app (a contract client,
  UI components). It must not carry cross-app logic.
- A suite depends on PPMA only through the published contract (`ppma-contracts` /
  `@ppma/contracts`), pinned to an exact version (ADR-0001). It develops against
  `ppma serve --profile fake`.
- Each suite repo enforces app independence in its own CI (a boundary check equivalent to
  PPMA's import-linter contracts).
- Where cross-app reasoning lives (in PPMA, or suite-supplied guidance PPMA loads) is a separate
  decision: see AGENTS.md §15.

## Consequences
- One CI pipeline, one contract pin and one PR per suite-level change. The app boundary is
  enforced by a check rather than by repo walls, so the check is mandatory, not optional.
- An app can still be moved into its own repo later with no code change, because it already
  depends on nothing but the contract.
- PPMA's existing per-app isolation does the runtime work: manifests are stored per app, the Gate
  validates every command against the target app's manifest, `/stream?app=X` delivers only
  messages targeted at X (plus untargeted PPMA events), and manifest validation forces each app's
  event, tool and resource names into its own namespace.
- Known gap: dev auth accepts any bearer token and does not bind it to an app, so isolation
  holds for well-behaved clients only. Fine for demos; real isolation waits on the auth decision
  (AGENTS.md §15).
