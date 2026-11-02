# Linkie contracts

Documentation-only location for the intended independently consumable protocol definitions
and clients. No generated schemas, implementation, build configuration or package exists yet.

- [Memory submission v1](../docs/specs/memory/observation-submission.md): accepted design.
- [All Memory boundaries](../docs/linkie-roadmap.md#12-boundary-register): remaining contract work.
- [Package dependencies](../docs/protocols/package-dependencies.md): proposed dependency rules.
- [Six-package plan](../docs/linkie-roadmap.md#2-six-package-separation): providers and consumers.

The intended organization is `external/apps`, `ppma/{memory,proactivity,missions}` and minimal
shared wire values under `common`. Exact distributions/import names and client packaging must
be decided explicitly. The legacy north-contract implementation remains in the PPMA source baseline.
