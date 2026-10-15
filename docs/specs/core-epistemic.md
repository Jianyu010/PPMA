# Core epistemic — context selection (PPMA#112)

Every model question used to receive the whole compiled context (`Pipeline._context`) as JSON:
memory, hubs, state records, manifests, the trigger and the guide. That grows with the user's
history and cost, raises latency, can exceed a model's context window, and buries the facts that
matter. This spec defines the bounded, relevant context each question gets instead. The code is
`src/ppma/core/pipeline/context_select.py`; the budgets are the constants at its top.

## The context compiler

`Pipeline._context` still assembles the **full** living state. It stays the single source. A
per-task selector then returns a bounded subset, and `Pipeline._question` records what was
selected in the decision basis (`BasisRef("context", "…")`), so `explain` shows what the model
saw (invariant 9). The model question is built from the selection; consolidation and surface
maintenance still read the full context.

Questions that go through the selector:

| Task | Port | Site |
|---|---|---|
| `memory.interpret` | `extract` | `pipeline.intake.intake` (intake) |
| `surface.action` | `generate` | `Pipeline._action` (action) |
| `surface.command` | `decide` | `Pipeline._action` (per candidate) |

`surface.action_plan` parses the generation's review. On the bounded LLM path it also receives
registered tool contracts, standard command contracts, the clock and selected hubs, so argument
schemas are not lost between review and extraction. This wrapper does not use the selector's
`surface.action_plan` budget; it preserves whole contracts rather than truncating schemas.
Dispatch review (`pipeline.dispatch`) sends the authorized scope and candidate separately.

Bounded action/scoring questions retain the contract-derived `standard_commands` catalog as a
fixed field alongside app tools. `memory.interpret` does not include this command catalog.
Batch intake's model-facing schema binds event indexes and generated proposals back to actual
events; see `docs/llm-performance.md`. Full-context built-in inference remains unchanged.

## Selection rule

Deterministic and pure. Highest priority first; an element that does not fit under the budget is
dropped and the rest continue. Fixed fields are always kept: `trigger`, `clock`, and the intake
`event` or the action `diff`.

| Priority | Element |
|---|---|
| fixed | trigger, clock, event / diff |
| 10 | the hubs the question touches — the diff's hubs, or every hub while interpreting a new event (the event is not in memory yet) |
| 15 | the memory items those hubs attach |
| 20 | state records (commands, dispatches, timers, calibration), newest first |
| 30 | manifests (app + tools) |
| 40 | identity items — `goal`, `preference`, `pattern`, `relation`, `procedure` |
| 50 | recent event-derived items (`episode`, `fact`), newest first |
| 60 | the top of the suite guide (`GUIDE_CHARS` characters) |

The summary is one compact string, e.g. `memory.interpret:8 items/6210 chars bounded`; the
qualifier is `full`, `bounded`, or `truncated`.

Fixed fields cannot be dropped, so when the trigger, the intake event or the action diff alone
exceed the budget the selector truncates their longest string leaves — longest first, path order to
break ties — replacing each with a visible `…[truncated N chars]` marker, and finally reduces the
event to its identity. The returned selection never exceeds the budget, and the input context is
never mutated (the fixed fields are copied first).

The `surface.command` question merges the command candidate into the state only after selection.
So each candidate is selected for with `select_context(context, "surface.command",
reserve=len(candidate_json))`: the effective budget drops by the candidate's serialized size, the
merged `DecideRequest.state` fits the budget, and the basis records the size actually sent (the
selected context plus the candidate) via `Selected.sized`.

## Budgets

Characters of the JSON sent to the model, per task (`BUDGETS`):

| Task | Budget (chars) |
|---|---|
| `memory.interpret` | 16 000 |
| `surface.action` | 24 000 |
| `surface.command` | 16 000 |
| `surface.action_plan` | 8 000 |
| `dispatch.review` | 8 000 |

## Measurement (demo take, 2026-10-13)

Measured by `tests/api/test_demo_context.py` over the S1+S2 demo take. The largest action-phase
question (the S1 cross-app review, the "1 400 events" case):

| Task | Full context | Selected | Reduction |
|---|---|---|---|
| `surface.action` | 42 152 chars | 23 934 chars | ~43% |
| `surface.command` | 42 152 chars | 15 893 chars | ~62% |

With a long history the full context grows without bound; the selected size stays under budget.

## The hand-written fallback

The built-in/replay demo inference (`builtin:demo-health`) derives events by scanning the whole
item history, so it cannot run on a hub-scoped selection without changing its decisions. The
bootstrap wiring keeps the full context for it (`bounded_context=False` in `_build_demo`); a
real-inference wiring uses the bounded default. This is the named switch: `Pipeline(bounded_context=…)`.
