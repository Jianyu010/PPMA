- 2026-10-26 — **Execution-policy defaults follow the tool's effect (#1102)**: a manifest that
  omits `default_threshold` now seeds create 0.6, reversible update 0.7, irreversible update,
  delete and external 0.85, none 0.0 and send 0.85 (still always asked); the bridge refreshes a
  row still at `origin: default` when the manifest default changes, and asks for a command with
  no confidence whatever the threshold (ADR-0045). `obsidian.update_note`, an irreversible
  whole-note replacement, stops overriding the default with 0.5 and inherits 0.85.
