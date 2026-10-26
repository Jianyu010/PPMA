- 2026-10-26 — **An unknown statement origin reads as `inferred` (#1480)**: `StatementOrigin` now
  falls back as `docs/contract.md` promised (ADR-0024): a well-formed origin a reader does not know
  reads as `inferred` and is logged; a wrong-case, empty or non-string origin still fails, as for
  `ToolEffect`.
