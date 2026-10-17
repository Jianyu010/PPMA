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

1. In a PR, bump `version` in `pyproject.toml` (0.x: minor bump for breaking changes, patch
   otherwise) and turn `CHANGELOG.md`'s `Unreleased` lines into a dated `## X.Y.Z — YYYY-MM-DD`
   section.
2. Once the PR is on `main`, `.github/workflows/release-contracts.yml` sees a version with no
   `contracts-v*` tag (`scripts/verify_release.py --plan`), runs `make check`, and creates the tag
   and the GitHub Release with the wheel + sdist at that commit. Do not push tags by hand.
