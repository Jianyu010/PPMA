# PPMA — Persistent Proactive Management Agent

An agent that manages open-ended projects persistently and proactively. Built memory-first: it
maintains a project's living state, turns every event into propagation through that state, and acts
proactively through apps. Goal-driven agents are bounded tools it launches, not the system itself.

![PPMA system map](docs/architecture/system-map.svg)

Apps report facts from the north (natively or through `ppma-bridge`); agents consult its memory from
the west; third-party agents take delegated missions to the east; model vendors and storage sit to
the south. Details: [`ARCHITECTURE.md`](ARCHITECTURE.md) §2.

- Start here: [`AGENTS.md`](AGENTS.md) (for agents and humans alike)
- Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- North contract (apps ⇄ PPMA): [`docs/contract.md`](docs/contract.md)
- Decisions: [`docs/adr/`](docs/adr/README.md)
- Vision: [`docs/vision/`](docs/vision/)

## Run the fake backend

```bash
uv run ppma serve --profile fake            # 127.0.0.1:8765, in-memory + fake adapters
```

This serves the north contract v0 (docs/contract.md §8) on deterministic fake models and
in-memory storage — the mock backend app repos develop against. The conformance suite runs against
any running backend: `PPMA_BASE_URL=http://127.0.0.1:8765 uv run pytest --pyargs ppma_conformance.suite`.

Status: see `AGENTS.md` §2.
