# ADR-0028: HyperAgent: scope, a shared port contract, failures and one retry level

- Status: Accepted (2026-10-16, owner, #334)
- Date: 2026-10-16
- Issues: #153 (this ADR), #331 (port rules), #333 (task registry), #157 (call policy),
  #161 (conformance kit), #159 (trust levels); tracker #162
- Amended: 2026-10-17 (Amendment 1, owner: no rate limits); 2026-10-19 (Amendment 2, proposed,
  #855: the dispatch roster); 2026-10-27 (Amendment 3, #763: decision 4 landed)
- Amends: `docs/specs/epistemic-core-v0.md` §15 (who retries a transport failure), once #157's
  call policy exists

## Context

ADR-0026 made `ask` the one south boundary: every model question the Epistemic Core puts is an
`AskRequest` answered by an `Agent`, and missions run as one `mission.run` ask behind the
`Harness` port. The two ports live in `hyper_agent/ports/`; the adapters in
`hyper_agent/adapters/`. The HyperAgent tracker (#162) lists the work that will fill the layer:
routing and fallback (#156), the answer contract (#155), timeouts, retries and budgets (#157),
record/replay (#158), trust levels (#159), a conformance kit (#161).

That work is starting in parallel with the Core and the bridge. Four things are not written down
anywhere, and each is a way for the layer to stop being thin or for its edge to blur:

- **Who owns the ports.** They sit in HyperAgent's package, but they describe what the Core and
  Missions need. An adapter-side change to a port is a change to the Core's interface.
- **Who retries.** On `main` the OpenAI-compatible client retries a call once, and the lane then
  retries the whole trigger (six attempts with a live agent). #157 warns the two levels must not
  multiply; spec §15 says the lane retries transport failures.
- **Where prompts live.** The Core holds the task framings (`epistemic-core-v0-prompts.md`);
  adapters render them (`_render.py`). Nothing says what an adapter may add.
- **The task names.** The task on a request is the routing key, but the names are spelled in
  several modules and a misspelt routing key silently reaches the default agent.

Alternatives considered: putting HyperAgent inside the Runtime (rejected: the Core calls `ask`
in the middle of deliberating, so the Runtime would sit in every model call or the Core would
import upward; the Runtime owns *when*, HyperAgent owns *how to talk to an engine*); a "sans-IO"
Core that emits ask-intents for the Runtime to perform (not rejected on merit, but a larger
redesign than this ADR; it would need its own).

## Decision

1. **Scope.** HyperAgent is PPMA's one formatted interface to every AI entity: model vendors
   (south) and third-party agents (east). **In:** the `ask` and `Harness` ports, routing by task
   and media, vendor translation and rendering, answer validation and the one re-ask, the call
   policy (timeouts, retries, budgets; no rate limits, Amendment 1), record/replay, provenance
   and usage stamping,
   engine trust levels. **Never in:** deciding what is true, committing, calibration
   (invariant 10), context selection, the System-1 → System-2 escalation decision, a mission's
   lifecycle and sandbox (Missions, ADR-0029), storage adapters. External memory systems (Mem0
   and similar) plug in only as Storage's derived `Index`, never through HyperAgent.

2. **The ports are a shared contract.** `hyper_agent/ports/` (`ask`, `harness`, `errors`,
   `types`, `tasks`) changes only in a PR the Core side reviews, and a port change updates the
   conformance kit in the same PR. Adapters change freely as long as they pass the kit. When #152
   lands the ports move into `common` and this rule becomes structural.

3. **Task names are a registry.** Every task the Core or Missions ask is a member of one
   `StrEnum` in `hyper_agent/ports/tasks.py` (#333). A routing key must name a task, or a dotted
   prefix of one, with an optional media class; an unknown key fails at startup. Adding a task is
   a Core change plus a registry entry.

4. **Prompts: the Core says what, HyperAgent says how, domain knowledge is in neither.** The Core
   owns each task's framing, its question and its answer shape (the prompts doc). An adapter owns
   only the rendering for its engine: chat roles, CLI flags, how a schema is shown, the repair
   message of the one re-ask. An adapter adds no task-specific or domain text. What an app's data
   means reaches the model through plug-in descriptions and memory (ADR-0013, ADR-0025), never
   through adapter prompts. The exception this decision recorded is gone (Amendment 3, #763): the
   framing and the `MissionAnswer` shape now live in the Core and ride on `DispatchEnvelope`.

5. **Adapters classify failures; they don't hide them.** Every adapter raises
   `TransientInferenceError` (a retry may succeed: timeout, 429, 5xx, dropped connection),
   `PermanentInferenceError` (it won't), or a subclass. Anything else counts as permanent
   (`is_transient`). Budget exhaustion is its own permanent class, `BudgetExhaustedError`, so the
   Core can tell "out of budget" from "engine down" and decide what to do. Error messages never
   contain request content.

6. **One retry level per call.** HyperAgent's call policy (#157) owns retries of one engine call:
   bounded, with backoff, inside the request's `deadline` and `AskBudget`, never after a reply
   delta was forwarded. Adapters do not retry on their own. The lane keeps a trigger-level retry
   only for outages longer than one call's budget, with a small attempt count (two, for live
   agents), so the worst case is documented and bounded. Until #157's policy exists, today's
   behaviour (spec §15) stands.

7. **Answers are honest.** `calibrated` is `True` only when the engine really is calibrated (a
   JEV-class model on a closed-option ask); every LLM answer says `False` and the Core
   calibrates. Provenance names the agent that actually answered (the router passes it through);
   a replayed answer is labelled replay, a live one never is (#328).

8. **Trust levels are a second check, not the first.** What may leave PPMA, and to which engine,
   is the Core's gate (flow policy, #137, #159). HyperAgent re-checks it per engine and refuses,
   with a permanent error, a request whose labels the engine is not cleared for, the way the
   bridge re-checks what goes to an app. That needs labels on the shared ports: every `ContextBlock`,
   `Attachment` and the envelope's `ContextItem` gains a set of sensitivity labels (`health`,
   `financial`, `personal`, `general`; #137's set) that the Core's gate stamps before a request is
   routed. Free text the Core writes into a request (instructions, question; an envelope's goal,
   completion criteria and stop conditions) can carry the same data, so each request and envelope
   also carries the **union** of the labels of everything that informed it. An engine must be
   cleared for every label in that union (mixed context is never reduced to one label). This
   is a port change under decision 2, made with #159. Until it lands, the Core's gate is the only
   check. *(Landed 2026-10-17 with ADR-0033: `ports/trust.py`, `ClearedAgent`.)*

9. **The conformance kit is the admission test.** An adapter is part of PPMA when it passes the
   kit (#161) in `make check`: answer shapes, the one re-ask, failure classes, honesty, budget.
   The kit runs against fake transports; no real model calls (invariant 12).

## Consequences

- HyperAgent work and Core work can proceed in parallel against a written edge: the port files
  and the kit are the meeting point; anything else on either side is that side's business.
- `LLMClient`'s own retry goes once #157's call policy lands, and the lane's live-agent attempt
  count drops to match (Runtime side, #331). Spec §15 is updated in that PR.
- `ports/errors.py` gains `BudgetExhaustedError` (#331, raised under #157).
- `ARCHITECTURE.md` (HyperAgent section) points here. Invariant 5 (engine independence) and 6
  (no adapter imports) are unchanged.
- Two port changes follow from this ADR, each under decision 2: sensitivity labels on context,
  attachments and the dispatch envelope (decision 8, #159), and the mission framing and answer
  shape on the envelope (decision 4).
- An adapter that wants a domain hint in its prompt is the signal that a plug-in description or a
  memory entry is missing; that is fixed on the Core side, not in the adapter.

## Amendment 1 (2026-10-17, owner): no rate limits

PPMA imposes no rate limits on engine calls, per engine, per class or per space. The call policy
is timeouts, one level of retries and budgets only. An engine's own refusal (an HTTP 429) is a
transient failure the call policy retries with backoff, like any other. A cap on spending is a
budget (`BudgetExhaustedError`), never a cap on how often PPMA may ask.

## Amendment 2 (proposed, 2026-10-19, #855): a dispatch roster — engines checked in, chosen by difficulty

The engine manager detects the CLI agents on the machine (`claude`, `codex`, `opencode`) and every
slot configured as an openai engine; the owner checks agents in and out, and engines.json keeps
only those booleans. The Core judges a dispatch's `difficulty` (`easy` / `medium` / `hard`) and
never names an engine; `choose` in `adapters/harnesses/roster.py` picks the checked-in, available
engine whose trust clears the envelope — model and reasoning effort by difficulty, workspace-
capable CLIs before URL engines — and `RosterHarness` runs the mission on it (Claude Code through
the `mission_harness` agent; codex and opencode as workspace-write `CliAgent`s under the mission
sandbox). The choice is recorded on the result (`engine`), with the agent in its provenance; with
nothing checked in the fallback is today's `AskHarness` over the main agent, so nothing regresses.

## Amendment 3 (2026-10-27, #763): decision 4's exception removed — the Core owns mission framing

Decision 4's exception is closed. The mission framing and answer shape moved out of
`AskHarness` into the Core: `core/mission_control/framing.py` holds `MISSION_FRAMING` (the text
the prompts doc §8 documents) and `MISSION_ANSWER_SCHEMA` (the shared
`hyper_agent/ports/mission.py` `MissionAnswer` model). `DispatchEnvelope` gains two optional
fields, `instructions` and `answer_schema`, and every runtime envelope construction site fills
them. Both mission harnesses now render the Core's framing verbatim and advertise the Core's
shape, parsing the answer with the same shared model that schema is derived from; the
`WorkspaceHarness` adds only what its own capability needs — its sandbox
paragraph and the `artifacts` property — so the Core stays unaware of which harness runs. A
mission envelope with empty `instructions` fails closed instead of reaching a model with no task
text. The conformance kit covers the round trip for both harnesses, and the migration is
additive: `""` and `None` keep their documented defaults, so no stored dispatch changes meaning.
