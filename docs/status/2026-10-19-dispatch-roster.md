- 2026-10-19 — **Dispatch picks a checked-in agent (#855)**: the engine manager detects the CLI
  agents on the machine and every slot configured as an openai engine, and the owner checks agents
  in or out (`GET`/`PUT /_local/engines/dispatch`, persisted as booleans only; the GUI lists them
  next to the Main agent). The Core judges a dispatch's `difficulty` (`easy`/`medium`/`hard`, a
  tolerant answer field); HyperAgent's `RosterHarness` picks the checked-in, available, trusted
  engine by it — model and reasoning effort per difficulty, workspace-capable CLIs before URL
  engines — and records `engine: <kind>[:<model>] effort=<e>` on the dispatch result, with the
  agent in its provenance. With nothing checked in the main agent answers in text, as before;
  `--agent claude-code` counts as checked in implicitly. ADR-0028 Amendment 2 is proposed.
