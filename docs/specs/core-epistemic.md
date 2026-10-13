# Core epistemic — context selection (PPMA#112)

Every model question used to receive the whole compiled context (`Pipeline._context`) as JSON:
memory, hubs, state records, manifests, the trigger and the guide. That grows with the user's
history and cost, raises latency, can exceed a model's context window, and buries the facts that
matter. This spec defines the bounded, relevant context each question gets instead. The code is
`src/ppma/epistemic/_context_select.py`; the budgets are the constants at its top.

## The context compiler

`Pipeline._context` still assembles the **full** living state. It stays the single source. A
per-task selector then returns a bounded subset, and `Pipeline._question` records what was
selected in the decision basis (`BasisRef("context", "…")`), so `explain` shows what the model
saw (invariant 9). The model question is built from the selection; consolidation and surface
maintenance still read the full context.

Questions that go through the selector:

| Task | Port | Site |
|---|---|---|
| `memory.interpret` | `extract` | `_pipeline_intake.intake` (intake) |
| `surface.action` | `generate` | `Pipeline._action` (action) |
| `surface.command` | `decide` | `Pipeline._action` (per candidate) |

`surface.action_plan` parses the generation's own output (not the compiled context), and dispatch
review (`_pipeline_dispatch`) already sends only the authorized scope and the candidate; neither
needs the selector. Both still have budgets defined.

## Selection rule

Deterministic and pure. **The whole surface goes into every question** (PPMA#197): every hub and
every memory item a hub attaches, outside the budget, like the guide. The surface is what PPMA
attends to, so a question never gets a query-matched slice of it. The budget bounds only what is
off the surface. Highest priority first; an off-surface element that does not fit under the budget
is dropped and the rest continue. Fixed fields are always kept: `trigger`, `clock`, and the intake
`event` or the action `diff`.

| Priority | Element |
|---|---|
| fixed | trigger, clock, event / diff |
| outside the budget | the whole surface: every hub, then the memory items hubs attach (first in `memory`, item-id order) |
| outside the budget | the suite guide, whole up to `GUIDE_CHARS` (PPMA#191) |
| 12 | intake only: the incoming event's own app manifest (PPMA#197) |
| 17 | intake only: off-surface memory about the incoming event's app(s), newest first (PPMA#197) |
| 20 | state records (commands, dispatches, timers, calibration), newest first |
| 30 | manifests (app + tools); intake sends only the incoming event's app(s) |
| 40 | identity items — `goal`, `preference`, `pattern`, `relation`, `procedure` |
| 50 | recent event-derived items (`episode`, `fact`), newest first |

The summary is one compact string, e.g. `memory.interpret:20 items/15900 chars bounded; surface
7 hubs/7 items/52363 chars`: `items` counts every memory item sent, `chars` the budgeted part (or
the whole question, when the pipeline reports the size actually sent), and the surface is measured
on its own so its size shows in every decision basis. The qualifier is `full`, `bounded`, or
`truncated` (of the off-surface part).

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

### The whole surface (PPMA#197, 2026-10-14)

The surface sent whole, measured on stored takes (state at the take's end, intake question for a
`diet.meal_logged`, guide at its cap):

| Take | Surface | Whole question |
|---|---|---|
| LLM take (`--inference record`), end of the history import, 648 events | 7 hubs / 7 items / 52 363 chars | 88 353 chars |
| Fixture take, end of S1+S2, 782 events | 17 hubs / 16 items / 80 828 chars | 116 668 chars |

About 73% of the attached items' size is replicas (one learned pattern carries 43). The surface
grows with evidence, not with what PPMA knows. A concise surface that still gives every question
full knowledge is tracked separately.

## The hand-written fallback

The built-in/replay demo inference (`builtin:demo-health`) derives events by scanning the whole
item history, so it cannot run on a hub-scoped selection without changing its decisions. The
bootstrap wiring keeps the full context for it (`bounded_context=False` in `_build_demo`); a
real-inference wiring uses the bounded default. This is the named switch: `Pipeline(bounded_context=…)`.
