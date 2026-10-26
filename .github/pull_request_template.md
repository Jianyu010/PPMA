Closes #<!-- issue number: issue first, PR next (AGENTS.md §12) -->

## What and why

<!-- One concern per PR. Link the spec/plan/ADR if there is one. -->

## Checklist

- [ ] `make check` passes locally
- [ ] Use cases declaration completed (exactly one of the three forms below; see `docs/specs/regression-scenarios.md` §11.2).

<!-- Replace TODO with exactly one of:
     added <scenario/case>, updated <scenario/case>,
     or not needed, because <concrete reason>.
     TODO is intentionally invalid until edited. -->
Use cases: TODO
- [ ] Docs updated in this PR where behavior changed: `docs/contract.md`, `ARCHITECTURE.md`, a status entry file in `docs/status/` (`AGENTS.md` §2; not §2 itself)
- [ ] Contract changed? `make contracts` committed; breaking ⇒ version bump + `contracts/CHANGELOG.md`
- [ ] Changes an invariant, boundary, contract shape or stack? ⇒ new ADR in `docs/adr/`
- [ ] No real model calls outside `@pytest.mark.live` tests
- [ ] Open as a draft until ready; mark ready for review to start CI (ADR-0021)

**Reviewer (maintainer, optional; no PR needs `ready`, ADR-0021 Amendment 6):** invariants no check covers — provenance recorded
(§4 inv. 9), emitted confidence calibrated (10), pinned settings untouched (11); CI-sensitive files
flagged by `hygiene` read line by line; docs and ADR in this PR where needed.
