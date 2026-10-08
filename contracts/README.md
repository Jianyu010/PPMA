# ppma-contracts

The north contract: the API between apps and any PPMA backend. Narrative spec:
[`docs/contract.md`](../docs/contract.md). Decisions: ADR-0003…0007.

- `src/ppma_contracts/` — Pydantic models (source of truth) and the HTTP route table (`http.py`).
- `generated/` — `openapi.json` and `schemas/*.json`, exported by `make contracts`. **Never hand-edit.**
- `CHANGELOG.md` — every released version; breaking changes called out.

Consumers: TS apps use `@ppma/contracts` (generated from `openapi.json`, GitHub Packages).
Python consumers pin a git tag: `uv add "git+ssh://git@github.com/Jianyu010/PPMA.git@contracts-vX.Y.Z#subdirectory=contracts"`.

Rule: runtime dependency is Pydantic only; nothing here may import `ppma`.
