# ADR-0023: The package layout follows the component map

- Status: Accepted
- Date: 2026-10-13

## Context

`ARCHITECTURE.md` §2 (merged in #174) names seven components: API, Runtime, Epistemic Core (with
its memory kernel), Missions, Storage, HyperAgent and Common. The source tree still used the
earlier cut (`epistemic/`, `memory/`, `agents/`, `persistence/`, `gateway/`, `adapters/`), so every
reader needed a translation table between the picture and the code, the import-linter contracts
spoke in old names, and the demo-era `_pipeline_*.py` and `_demo_*.py` underscore files grouped
modules by prefix instead of by package.

Alternatives considered: keep the old names and carry the table (cheap now, confusing forever);
rename packages one at a time as each component's scope ADR lands (#153, #169; months of mixed
names); rename everything in one move (this ADR).

The bridge (`ppma-bridge`, #137) is a separate distribution installed on the user's machine or
phone with its own dependencies, so it cannot live under `src/ppma`, which builds the `ppma` wheel.

## Decision

1. **One directory per component** under `src/ppma/`, and nothing else beside the composition root
   and the command:

   | Component | Package |
   |---|---|
   | API | `ppma.api` |
   | Runtime | `ppma.runtime` (`ingress/`, `timers/`, `demo/` subpackages) |
   | Epistemic Core | `ppma.core`; facade `ppma.core.core`; `ppma.core.pipeline`; memory kernel `ppma.core.memory` |
   | Missions | `ppma.missions` |
   | Storage | `ppma.storage` = `ports/` + `adapters/` |
   | HyperAgent | `ppma.hyper_agent` = `ports/` + `adapters/` (`models/`, `harnesses/`, `replay/`) |
   | Common | `ppma.common` (empty until #152) |
   | Composition root | `ppma.bootstrap` (not a component) and `ppma.cli` |

   `ppma.core` means the Epistemic Core. In prose, say "Epistemic Core (`ppma.core`)". "PPMA core"
   stays the product metaphor only.

2. **Everything else is sorted inside its component.** Underscore prefixes go where a subpackage
   now groups the files (`_pipeline_intake.py` → `pipeline/intake.py`, `_demo_mail.py` →
   `models/demo/mail.py`); privacy is the package's `__init__` exports plus #152's star rule.
   `_sqlite_common.py` and `_llm_prompts.py` keep their names.

3. **`tests/` mirrors `src/ppma/`** directory for directory. Helpers move with their tests.

4. **The bridge lives at the repo root**, `bridge/`, next to `contracts/` and `conformance/`: a uv
   workspace member with its own `src/ppma_bridge/`, `tests/` and `pyproject.toml`, forbidden by
   import-linter from importing `ppma` (as `conformance/` is). Built in #137, not here.

5. **Each component's `__init__.py` carries a docstring** naming its job as in `ARCHITECTURE.md`
   §2.2 (ruff D104 enforces presence).

6. **The move is behaviour-neutral.** `git mv` keeps history; only import paths, config and docs
   change. Provenance actor strings follow the module path (`ppma.core.memory.surface`); nothing
   in `ci/golden/`, the fixture packs or the cassettes embeds a module path. The scenario gate
   (`make scenarios` against `ci/golden/`) is the proof.

## Consequences

- `ARCHITECTURE.md` §3 and `AGENTS.md` §5 show real paths. Dated plans, specs and accepted ADRs
  keep the old paths; `ARCHITECTURE.md` §3 "Path translation" is the key.
- import-linter contracts are restated: invariant 3 (`ppma.core.commit` alone imports
  `ppma.storage.ports.write`), 4 (`ppma.missions` imports neither `ppma.storage` nor `ppma.core`),
  5 (vendor SDKs only under `ppma.hyper_agent.adapters` and `ppma.storage.adapters`), 6 (no
  component imports an `adapters` package; ports never import their adapters; only `bootstrap`
  does), a pure memory kernel (`ppma.core.memory` imports no other `core` module and no other
  component), `common` imports nothing, and the layers
  `api > runtime > (core | missions) > (hyper_agent | storage) > common`. #152 replaces the layers
  with independence contracts.
- `tests/test_layout.py` asserts that `src/ppma/` holds exactly the eight packages plus `cli.py`
  and that `tests/` mirrors them.
- Open branches must rebase across the move (announced on PPMA `main`); the conventional-commit
  scopes become `core`, `missions`, `storage`, `hyper_agent`, `common`, `bootstrap`.
- The scope decisions stay where they are: Missions (#169, whether `runtime/dispatches.py` moves
  into `missions/`), HyperAgent (#153), Common and the import rules (#152).
