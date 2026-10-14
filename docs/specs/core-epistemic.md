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

A command score no longer selects its own context: it reuses the action review's selection
(PPMA#234, below). `surface.action_plan` parses the generation's own output (not the compiled
context), and dispatch review (`_pipeline_dispatch`) already sends only the authorized scope and the
candidate; neither needs the selector. Both still have budgets defined.

An action review binds every command without a `hub_id` (and a dispatch without one) to the single
hub in its `diff`, so the command stays linked to the hub it serves and the hub resumes when its
outcome arrives; with several hubs under review an unbound command stays unbound and the reason is
recorded in the decision rationale (PPMA#215). A command whose `target` is its own tool `type`
(the model sometimes fills the target with the tool name) is rewritten to the type's namespace when
that names a known app, and the change is recorded in the rationale (PPMA#217). More generally,
`_normalise_target` leaves a command that already names a valid `(target, type)` and otherwise
rewrites it only when exactly one of `type`, `target` and `target.type` is a declared manifest tool
(then to that tool's app and name), recording `command <tool>: normalised from target=<t>,
type=<y>`; ambiguous or unknown candidates are left for the Gate (PPMA#238). The action question
also carries a fixed `standard_commands` vocabulary (the contract's `Kind.COMMAND` types), added
after selection with its size reserved from the budget, so a model may use a standard command
beside an app's own tools (PPMA#220). In the bounded (real-model) path the action plan question is
the review's prose plus a deterministic, sorted `allowed_commands` list — every manifest tool and
every standard command type, the latter targeted at the literal app the suite guide names — and the
model may propose only those `(target, type)` pairs; the hand-written fallback still receives the
prose alone (PPMA#238). The action phase prepares every candidate sequentially and
then scores them concurrently with `asyncio.gather`, consuming the results in candidate order so
the decision is identical to the sequential one (PPMA#226). At most `MAX_PARALLEL_SCORES` calls run
at once, and a failing score is re-raised only after every sibling has finished — the first failure
in candidate order, as the exception itself, so a lane retry never races an in-flight call.

Each command is scored against the same selected context the action review saw, with the candidate
merged in (PPMA#234), so the scorer and the reviewer judge the proposal against the same state. A
`withhold` answer is recorded in the decision rationale as `withheld by scoring: <type>`, in
candidate order. The rationale is public (returned by the explain endpoint), so it never carries the
decider's raw probability (invariant 10); the withhold's scored basis ref is still recorded in the
decision basis (invariant 9), exactly as for an issued command.

A proposed dispatch that would let the sandbox propose effects must carry an explicit
`authorized_scope` (PPMA#244). The plan's `DispatchCandidate.authorized_scope` is validated by
`_dispatch_scope.scope_problems` (`max_commands`, optional `unique_paths`, and `rules` of the
`equals` / `one_of` / `contains` / correlated shapes); a valid scope is serialized, sorted, into an
`authorized_scope` context item unless the fixture already supplied one. When any tool in
`tool_scope` has a manifest effect — or a tool no manifest declares, whose effect cannot be told —
and there is no valid scope, the dispatch is not queued and the reason is recorded in the decision
rationale like a hub note; a read-only (`effect: none`) dispatch needs none. At review,
`review_dispatch` first repairs each proposed command whose `type` one manifest app declares to that
app as its `target`, recording the repair in the rationale, then checks the repaired proposal
against the accepted scope, so a model that fills `target` with an address still passes the scope's
`commands.*.target` rule.

## Selection rule

Deterministic and pure. Highest priority first; an element that does not fit under the budget is
dropped and the rest continue. Fixed fields are always kept: `trigger`, `clock`, and the intake
`event` or the action `diff`.

| Priority | Element |
|---|---|
| fixed | trigger, clock, event / diff |
| 10 | the hubs the question touches — the diff's hubs, or every hub while interpreting a new event (the event is not in memory yet) |
| 15 | the memory items those hubs attach |
| 20 | state records a focus hub owns (its `hub_id`, under `value["hub_id"]` or `value["payload"]["hub_id"]`) or that are still-open `commands/` (no `outcome`), newest first |
| 30 | manifests (app + tools) |
| 40 | identity items — `goal`, `preference`, `pattern`, `relation`, `procedure` |
| 45 | other state records — settled commands of other hubs, other timers, `calibration/` and dispatch records — newest first (PPMA#222) |
| 50 | recent event-derived items (`episode`, `fact`), newest first |
| 60 | the top of the suite guide (`GUIDE_CHARS` characters) |

In a long take, state records used to rank above manifests and memory regardless of what the
question touched, so a big ledger of settled commands, timers and calibration filled the question
and dropped the manifests and identity items (PPMA#222). Now only the reviewed hub's records and
open commands keep the high priority; the rest rank after identity items, so the manifests and the
facts that matter survive the budget.

The summary is one compact string, e.g. `memory.interpret:8 items/6210 chars bounded`; the
qualifier is `full`, `bounded`, or `truncated`.

Fixed fields cannot be dropped, so when the trigger, the intake event or the action diff alone
exceed the budget the selector truncates their longest string leaves — longest first, path order to
break ties — replacing each with a visible `…[truncated N chars]` marker, and finally reduces the
event to its identity. The returned selection never exceeds the budget, and the input context is
never mutated (the fixed fields are copied first).

The command question does not select its own context (PPMA#234). Each candidate is scored as the
action review's selected context plus the candidate (`{**action_context, "candidate": candidate}`),
and the basis records the size actually sent (the selected context plus the candidate) via
`Selected.sized`. In the fixture/full-context mode the state is unchanged from before, so the
recorded take's `DecideRequest` bytes are identical.

## Budgets

Characters of the JSON sent to the model, per task (`BUDGETS`):

| Task | Budget (chars) |
|---|---|
| `memory.interpret` | 32 000 |
| `surface.action` | 48 000 |
| `surface.action_plan` | 8 000 |
| `dispatch.review` | 8 000 |

### Replica trimming (PPMA#209)

A memory item sent in a bounded question carries at most its newest three replicas
(`REPLICA_KEEP`), ordered by `observed_at` descending and `replica_id` ascending. A pattern item
otherwise carries every replica it accumulated, so one item alone can reach 18–20 KB and crowd out
this week's relevant memory; the intake budget could fit only about four items after hubs and the
manifest, and dropped the day before's over-target meals. When replicas are dropped the sent copy
gains `replica_count` (the original count) and `first_observed_at` (the oldest replica's time), so
the model still knows how much evidence the claim rests on. Trimming is pure — the stored item is
never mutated — and deterministic, and it applies only to a bounded question: `full_context` (the
hand-written fixture inference that scans whole items) and the stored memory keep every replica.
Ranking still uses the original item, so a dropped replica's source can still decide the order.


## Measurement (demo take, 2026-10-13)

Measured by `tests/api/test_demo_context.py` over the S1+S2 demo take. The largest action-phase
question (the S1 cross-app review, the "1 400 events" case):

| Task | Full context | Selected | Reduction |
|---|---|---|---|
| `surface.action` | 42 152 chars | 23 934 chars | ~43% |

With a long history the full context grows without bound; the selected size stays under budget.
The `surface.action` budget was raised from 24 000 to 48 000 chars in PPMA#213 after a real-model
rehearsal: at 24 000 chars the state records and only part of the manifests filled the question, so
no goal survived the cut and the model could not weigh the action against the user's aims.

## Core user rules (PPMA#110)

A `user.correction` always pins and a `user.request` always surfaces, and the user's answer to an ask (`command.outcome` with `path == "asked"` and `status == "executed"`) always surfaces as an `always_surface` episode carrying the outcome result, attached to the ask's hub when it has one (PPMA#250).

## The hand-written fallback

The built-in/replay demo inference (`builtin:demo-health`) derives events by scanning the whole
item history, so it cannot run on a hub-scoped selection without changing its decisions. The
bootstrap wiring keeps the full context for it (`bounded_context=False` in `_build_demo`); a
real-inference wiring uses the bounded default. This is the named switch: `Pipeline(bounded_context=…)`.
