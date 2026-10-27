# HyperAgent's minimal protocol (#412)

This is a **semantic map**, not a third API. The executable contracts remain
`Agent.ask(AskRequest) -> AskAnswer` in `hyper_agent/ports/ask.py` and
`Harness.run(DispatchEnvelope) -> DispatchResult` in `ports/harness.py`.
Core chooses what to ask; Missions owns a dispatch's lifetime; HyperAgent routes,
translates, invokes and validates. See ADR-0028, ADR-0029 and ADR-0033.

## Request: Command + Config + InputContext + OutputContract

| Meaning | Core's `Agent.ask` | Missions' `Harness.run` | Owner |
| --- | --- | --- | --- |
| Command (task, **not** an app Command) | `task`, `instructions`, `question` | `goal`, `completion_criteria` | Core / Missions |
| Config (bounds) | `AskBudget`, `deadline` | `Budget`, `deadline`, `stop_conditions`, `workspace`, `tool_scope` | Caller sets, HA / Missions enforces |
| InputContext (read-only facts) | `ContextBlock`, `Attachment`, `HistoryMessage`; approved `ToolSpec` | `ContextItem(ref, content)`, `transcript` | Caller selects and stamps |
| OutputContract | `TextShape`, `JsonShape`, `OptionsShape` | Completion criteria and the existing staged `MissionAnswer` schema | Caller (Core); harness may add a capability field |

The Core never sends provider keys, endpoint URLs, SDK objects or vendor-specific
payloads. Bootstrap and the adapter own those. A task is a semantic routing key
from `ports/tasks.py`, not a model name. Engine trust is checked **before**
egress; missing or unstamped labels fail closed (ADR-0033). Authorized tools
are not app Commands for a model to execute: Missions scopes execution,
while `AskHarness` exposes app effects only as *proposals*.

## Response: Output + optional OutputContext + Metadata

| Meaning | Existing value | Interpretation |
| --- | --- | --- |
| Output | Exactly one of `AskAnswer.text/json/options`; `DispatchResult.report/proposed_delta` | Validated response, never an authoritative commit |
| OutputContext? | Task-specific JSON; `DispatchResult.evidence/artifacts/report_for_worker/handoff_note` | Untrusted evidence or a candidate for an explicit Core/Missions consumer |
| Metadata | `ModelProvenance`, `Usage`, `calls`, `calibrated`, `DispatchOutcome` | The actual engine and physical usage, not an invented calibration |
| Error | `TransientInferenceError`, `PermanentInferenceError`, `AnswerShapeError`, budget errors | Typed failure; invalid output never becomes success |

**Output** answers the request. **OutputContext** is optional support: an
evidence reference, a derived observation, or a Mission continuation note.
It is *not Memory*. Only Core can review and commit a proposed fact;
Missions reviews handoff fields before reusing them. Nothing in HyperAgent
auto-writes storage, automatically reuses a prior answer as a future input,
or promotes an evidence reference to a committed entry.

### Core ask (no new envelope)

```python
request = AskRequest(
    task=Task.INGEST_GATE,
    instructions=core_framing,
    question="Digest this event?",
    context=(ContextBlock("EVENT", event_json, sensitivity=frozenset({"general"})),),
    shape=JsonShape(GateAnswer.model_json_schema()),
    budget=AskBudget(max_seconds=30),
    sensitivity=frozenset({"general"}),
)
answer = await agent.ask(request)  # validated JSON + honest provenance/usage
# Core alone validates the domain model and decides/commits its effects.
```

The Core's `Asks.json` handles request construction and Pydantic parsing.
Off-shape answers fail closed; an LLM must not claim a calibrated score.

### Mission dispatch (a proposal, not a write)

```python
envelope = DispatchEnvelope(
    dispatch_id=dispatch_id,
    goal="Draft a follow-up",
    completion_criteria=("One readable draft",),
    context=(ContextItem("mail:123", "Owner-approved excerpt"),),
    tool_scope=(),
    budget=Budget(max_wall_seconds=60),
    deadline=None,
    stop_conditions=(),
    workspace=mission_workspace,
    sensitivity=frozenset({"general"}),
    instructions=MISSION_FRAMING,  # ppma.core.mission_control.framing
    answer_schema=MISSION_ANSWER_SCHEMA,
)
result = await harness.run(envelope)
# result.evidence, result.artifacts and result.proposed_delta are staged;
# the Core reviews them before any authoritative state changes.
```

`instructions` and `answer_schema` are the dispatch's OutputContract, and they
are the **Core's** (ADR-0028 decision 4, #763): the framing text and the
`MissionAnswer` JSON schema live in `core/mission_control/framing.py`, the
runtime copies both onto every envelope, and a harness renders the framing
verbatim and parses the answer with the shared model that schema comes from.
A harness may add only what its own capability needs — the
`WorkspaceHarness` appends its sandbox paragraph and the `artifacts` property —
and writes no task text of its own. Empty instructions mean the Core supplied
none: a mission harness fails that dispatch closed rather than inventing a
framing.

**Migration.** Both fields are optional with defaults (`""` and `None`), so an
existing envelope keeps its meaning: no framing is an explicit failure on a
mission harness, and no schema means "use the shared `MissionAnswer` shape".
Nothing else on the envelope or in storage changed.

The `Harness` receives bounded, explicitly selected context. A future
dispatch gets earlier material only when Core/Missions explicitly places it
in a new `DispatchEnvelope` / `transcript`. No implicit continuity.

## Ownership and change test

- **Core**: chooses questions, labels context, controls escalation and
  authoritative decisions/commits. **Missions**: authorizes tools,
  supervises sandbox, deadlines and staging. **HyperAgent**: provider
  translation, trust recheck, retries/budgets, validation and metadata.
- **No extra protocol objects** or REST routes. The north contract is
  unchanged; see `docs/contract.md` and `ARCHITECTURE.md`.
- New adapters must pass the offline conformance suite (#161). A proposed
  optional port field needs an actual cross-task consumer, a migration plan
  and a conformance regression in the same PR. An invariant/boundary change
  needs an ADR; this document makes no such change.
