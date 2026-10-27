- 2026-10-27 — **Enum fallbacks accept digits and warn once per value (#1497)**: `StatementOrigin`
  and `ToolEffect` share `ppma_contracts.base.ENUM_VALUE_PATTERN` (`^[a-z][a-z0-9_]*$`), so an
  unknown value such as `app_v2` reads as `inferred` / `send` (ADR-0024) instead of failing
  validation; a malformed value still fails. Each distinct fallback value is logged at WARNING once
  per process, so a polled view no longer floods the log. `docs/contract.md` §3 defines a
  well-formed enum value.
