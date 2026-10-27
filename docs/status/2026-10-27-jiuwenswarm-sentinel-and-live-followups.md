- 2026-10-27 — **Sentinel and live-check follow-ups from #1563 (#807)**: `_sentinel_consequence`
  no longer calls a `present` sentinel a policy failure when the deployment claims `present`, the
  live sentinel check skips an uncalled tool for a permissive role instead of failing it (#1563
  F10), and its restart wait keeps watching through a JSON-RPC error reply (#1563 F4).
  Zero-network tests cover the sentinel reading and the restart wait.
