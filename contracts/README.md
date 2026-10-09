# ppma-contracts

The north contract: the API between apps and any PPMA backend. Narrative spec:
[`docs/contract.md`](../docs/contract.md). Decisions: ADR-0003…0007.

- `src/ppma_contracts/` — Pydantic models (source of truth) and the HTTP route table (`http.py`).
- `generated/` — `openapi.json` and `schemas/*.json`, exported by `make contracts`. **Never hand-edit.**
- `ts/` — the `@ppma/contracts` TypeScript SDK, generated from `openapi.json` at build time.
- `CHANGELOG.md` — every released version; breaking changes called out.

Rule: runtime dependency is Pydantic only; nothing here may import `ppma`.

## Consuming the contract

**Python** (`ppma-contracts`, via git tag — GitHub Packages has no Python registry). Pin an
exact release:

```toml
# pyproject.toml
ppma-contracts @ git+https://github.com/Jianyu010/PPMA@contracts-v0.1.0#subdirectory=contracts
```

**TypeScript**: not published for now (ADR-0015). `make contracts-ts` still generates the
`@ppma/contracts` types locally from `openapi.json`.

Consumers follow the tolerant-reader rule: ignore unknown fields and unknown message `type`s.
While on 0.x, a breaking change bumps the minor version.

## Releasing

1. Bump `version` in `pyproject.toml` (0.x: minor bump for breaking changes, patch otherwise)
   and add a matching `## X.Y.Z` section to `CHANGELOG.md`.
2. Push a tag: `git tag contracts-vX.Y.Z && git push --tags`.
3. `.github/workflows/release-contracts.yml` runs `make check`, verifies the tag version equals
   the package version (and that the CHANGELOG has a section for it), publishes the wheel + sdist
   as a GitHub Release.
