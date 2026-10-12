Closes #<!-- issue number: issue first, PR next (AGENTS.md §12) -->

## What and why

<!-- One concern per PR. Link the spec/plan/ADR if there is one. -->

## Checklist

- [ ] `make check` passes locally
- [ ] Docs updated in this PR where behavior changed: `docs/contract.md`, `ARCHITECTURE.md`, `AGENTS.md` §2 Status
- [ ] Contract changed? `make contracts` committed; breaking ⇒ version bump + `contracts/CHANGELOG.md`
- [ ] Changes an invariant, boundary, contract shape or stack? ⇒ new ADR in `docs/adr/`
- [ ] No real model calls outside `@pytest.mark.live` tests
