# ADR-0015: TS contracts are not published for now

- Status: Accepted
- Date: 2026-10-10
- Refines: ADR-0001 (its TS publishing bullet)

## Context
The first release (`contracts-v0.1.0`) failed at `npm publish`. GitHub Packages accepts only npm
packages scoped to the repo owner (`@jianyu010/…`), not `@ppma/…`. No consumer needs the TS
package: suite UIs talk only to their own app backends, which are Python (ppma-health-suite
ARCHITECTURE.md).

## Decision
- Release only the Python `ppma-contracts` (wheel + sdist on the GitHub Release; consumers pin
  the git tag).
- Remove the npm publish steps from `release-contracts.yml`. Keep `contracts/ts` and
  `make contracts-ts`, so the TS types can still be generated locally.
- Revisit when a TS consumer exists or the repos go public. The scope must then be the owner's
  (or a `ppma` org's).

## Consequences
- Releases need no `packages: write` permission.
- `@ppma/contracts` references in earlier ADRs are historical.
