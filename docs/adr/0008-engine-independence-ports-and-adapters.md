# ADR-0008: Engine independence via capability ports and adapters

- Status: Accepted; amended by ADR-0026 (`ask` replaces the capability ports) (2026-10-16)
- Date: 2026-10-08

## Context
PPMA must not depend on a specific inference engine or agent harness. Most AI capability comes
from external APIs (LLMs, JEV-class System-1 models); PPMA's work is at the harness level.

## Decision
- Core components call capability ports in `ppma.gateway`: `decide`, `extract`, `perceive`,
  `generate`, `embed`, and `Harness.run(JobEnvelope) -> JobResult`. Storage is behind
  `ppma.persistence` ports.
- Implementations live only in `ppma.adapters.{models,harnesses,storage}`. Vendor SDKs
  (anthropic, openai, the TypeSafe/JEV SDK, claude-agent-sdk, …) may be imported **only** there.
- `ppma.bootstrap` is the sole composition root.
- Every port has a deterministic `fake` adapter.
- South ports stay internal and unversioned until something outside this repo must implement them.

## Consequences
- Enforced by import-linter in CI, not by convention.
- Swapping or adding a model provider = one adapter + config, no core change.
