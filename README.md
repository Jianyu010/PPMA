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


## Local model settings (本地模型设置)

PPMA main repo has no existing frontend application; the demo Stage UI lives in the
separate health-suite repository. This branch adds a self-contained local operator
page without expanding the public north API.

Start the management page from a terminal:

~~~bash
uv run --locked ppma settings
~~~

Open http://127.0.0.1:8766 and paste the temporary access token printed in the
terminal. Use **URL + API Key** to configure an OpenAI-compatible base URL and model.
Settings are stored privately at ~/.config/ppma/model-settings.json (mode 0600).
Keys are never sent back to the browser. Restart the backend with:

~~~bash
uv run --locked ppma serve --profile demo --inference llm
~~~

Existing PPMA_LLM_BASE_URL, PPMA_LLM_MODEL and PPMA_LLM_API_KEY environment variables
override the saved values. The page also offers already-installed Claude/Codex/Gemini
CLI detection and a local-model option, but their runtime adapters are **not yet
implemented**. Likewise JEV and other dedicated System 1 models can be configured
as preferences only; the current one-model runtime is unchanged.

See docs/plans/model-settings-ui.md for scope and security details.
