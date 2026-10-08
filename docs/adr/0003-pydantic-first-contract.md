# ADR-0003: Contract authored Pydantic-first

- Status: Accepted
- Date: 2026-10-08

## Context
The north contract must be language-neutral for app repos, but cheap to author and evolve.
Alternatives considered: TypeSpec/OpenAPI-first (extra toolchain, clunky generated Python);
Protobuf + ConnectRPC (best breaking-change tooling, but app-defined dynamic payloads become
`Struct` everywhere).

## Decision
- Pydantic v2 models in `contracts/src/ppma_contracts/` are the source of truth.
- Endpoints are declared as a route table in `ppma_contracts.http`; the core API mounts handlers
  onto that same table, so the published OpenAPI cannot drift from the server.
- An export script writes `contracts/generated/openapi.json` + `schemas/*.json` (committed).
- TS SDK is generated from `openapi.json`.
- `ppma-contracts` runtime dependencies: Pydantic only.

## Consequences
- Generated files are never edited by hand; CI fails if they differ from a fresh export.
- Breaking changes detected with `oasdiff` against the last `contracts-v*` tag.
