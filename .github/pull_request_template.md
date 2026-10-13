Closes #<!-- issue number: issue first, PR next (AGENTS.md §12) -->

## What and why

<!-- One concern per PR. Link the spec/plan/ADR if there is one. -->

## Checklist

- [ ] `make check` passes locally
- [ ] Docs updated in this PR where behavior changed: `docs/contract.md`, `ARCHITECTURE.md`, `AGENTS.md` §2 Status
- [ ] Contract changed? `make contracts` committed; breaking ⇒ version bump + `contracts/CHANGELOG.md`
- [ ] Changes an invariant, boundary, contract shape or stack? ⇒ new ADR in `docs/adr/`
- [ ] No real model calls outside `@pytest.mark.live` tests
- [ ] Behaviour changed on purpose? `make scenarios-bless` and the new `ci/golden/` committed
- [ ] Open as a draft until ready; mark ready for review to start CI (ADR-0021)

**Reviewer (maintainer), before adding `ready`:** invariants no check covers — provenance recorded
(§4 inv. 9), emitted confidence calibrated (10), pinned settings untouched (11); CI-sensitive files
flagged by `hygiene` read line by line; docs and ADR in this PR where needed.
