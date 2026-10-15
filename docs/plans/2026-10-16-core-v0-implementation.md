# Epistemic Core v0: implementation plan (PPMA#281)

- Spec: [`docs/specs/epistemic-core-v0.md`](../specs/epistemic-core-v0.md) and
  [`epistemic-core-v0-prompts.md`](../specs/epistemic-core-v0-prompts.md) (draft, #280). Where this
  plan and the spec disagree, the spec wins unless the deviation is listed in §12 with its reason.
- Branch: `feat/core-v0` on top of `route-a/real-model` (after #282 merged `main` into it). One
  draft PR for the whole branch; Conventional Commits, one or a few commits per milestone.
- Rollout: v0 is **new modules selected in `bootstrap`** (`--core v0`). `--core legacy` (default)
  keeps the current pipeline and the fixture take byte-identical.

This document is the contract between the people and agents implementing the milestones in
parallel: shared type names, state keys, module boundaries and the seams into the Runtime. Keep
it current when something changes.

## 1. Working rules (every milestone)

- AGENTS.md §4 invariants are absolute. No import-linter ignores. Only `ppma.core.commit` imports
  `ppma.storage.ports.write`; no component imports an `adapters` package; vendor SDKs only under
  `hyper_agent/adapters` and `storage/adapters` (v0 needs none: subprocess + urllib are stdlib).
- `make check` green at every pushed commit: `make fmt` first, then `make lint types arch test`
  (fast loop), then the full `make check` (adds conformance-fake and contracts checks).
- mypy `--strict`; every module has a docstring (D100/D104); modules stay under ~300 lines, split
  by responsibility rather than growing one file. Pydantic models at boundaries (anything stored or
  parsed from a model answer), plain dataclasses or functions inside. Async for I/O. Datetimes are
  timezone-aware UTC. Ids are ULIDs from an injected `ids: Callable[[], str]`.
- No real model calls in default tests (invariant 12). `FakeAgent` only; live tests are
  `@pytest.mark.live` (excluded by default: `addopts -m "not live"`).
- `tests/` mirrors `src/ppma/`. A new module goes into `tests/test_layout.py`'s `COMPONENTS` list
  (M11 does this once for all new modules; earlier milestones leave the list alone).
- The old pipeline (`core/pipeline`, `core/memory`, `core/deliberation`) is **not touched**, except
  the additive seams in §9. `route-a/real-model`'s stopgaps are not ported.

## 2. Module layout

```
src/ppma/hyper_agent/ports/ask.py              M1  the `ask` Protocol and its value types
src/ppma/hyper_agent/ports/errors.py           M1  + AnswerShapeError (permanent)
src/ppma/hyper_agent/adapters/agents/          M1  _render.py, _schema.py, fake.py, claude_code.py,
                                                   openai_compat.py, replay.py, routing.py
src/ppma/hyper_agent/adapters/harnesses/ask.py M9  AskHarness: Harness.run over an Agent
src/ppma/hyper_agent/adapters/replay/cassette.py M1 + AskRecord / AskPayload (additive)
src/ppma/core/surface/                         M2  entry.py, primitives.py, verbs.py, categories.py,
                                                   render.py, chunking.py (M6), size.py (M10)  — PURE
src/ppma/core/plugins/                         M3  records.py, registry.py, validate.py
src/ppma/core/skeleton/                        M4  nodes.py, links.py, explain.py
src/ppma/core/ingestor/                        M5  answers.py, prompts.py, gate.py, extract.py,
                                                   jurisdiction.py, ingestor.py, batch.py (M6), trim.py (M10)
src/ppma/core/commander/                       M7  answers.py, prompts.py, wakes.py, call.py, tools.py,
                                                   plans.py (M8), exit_check.py, commander.py
src/ppma/core/prompts.py                       M5  the shared preamble (prompts doc)
src/ppma/core/v0.py                            M11 EpistemicCoreV0: the facade the Runtime holds
src/ppma/core/views_v0.py                      M11 about_me from the external surface; explain via skeleton
src/ppma/core/core.py                          seam  Core Protocol (duck type of EpistemicCore)
src/ppma/core/commit.py                        seam  command_id(), emit(), register_plugin(), spaces marker
src/ppma/core/triggers.py                      seam  SURFACE_TRIGGER_PREFIXES
src/ppma/runtime/service.py                    seam  uses the prefixes; recovers spaces from state
src/ppma/bootstrap/__init__.py, cli.py         M11 --core, --agent, --agent-model, --plugins
contracts/src/ppma_contracts/standard.py       M6  import.* / ppma.import_* ; explain.py (M4): summary, steps
```

`tests/` mirrors this: `tests/hyper_agent/adapters/agents/`, `tests/core/surface/`, `tests/core/plugins/`,
`tests/core/skeleton/`, `tests/core/ingestor/`, `tests/core/commander/`, `tests/core/test_v0.py`,
`tests/api/test_v0_system.py`, `tests/api/test_v0_rules.py`, `tests/live/test_v0_live.py`.

## 3. The `ask` boundary (M1)

`hyper_agent/ports/ask.py` — frozen dataclasses (the south side is structural typing, like `models.py`):

```python
class ContextBlock:   label: str; content: str; media_type: str = "application/json"   # or "text/plain"
class Attachment:     name: str; mime_type: str; data: bytes | None = None; uri: str | None = None  # exactly one
class TextShape:      pass
class JsonShape:      schema: Mapping[str, Any]            # JSON Schema (Pydantic's model_json_schema())
class OptionsShape:   options: tuple[str, ...]             # >= 2, unique (the System-1 shape)
AnswerShape = TextShape | JsonShape | OptionsShape
class ToolSpec:       name: str; description: str; schema: Mapping[str, Any]   # missions only
class AskBudget:      max_seconds: float = 120.0; max_tokens: int | None = None; max_cost_usd: float | None = None
class AskRequest:     task: str; instructions: str; question: str; shape: AnswerShape
                      context: tuple[ContextBlock, ...] = (); attachments: tuple[Attachment, ...] = ()
                      tools: tuple[ToolSpec, ...] = (); budget: AskBudget = AskBudget(); deadline: datetime | None = None
class AskAnswer:      text: str | None; json: Any | None; options: Mapping[str, float] | None
                      calibrated: bool; provenance: ModelProvenance; usage: Usage; calls: int = 1
class Agent(Protocol):
    @property
    def name(self) -> str: ...
    async def ask(self, request: AskRequest) -> AskAnswer: ...
```

- `task` is the routing key (`ingest.gate`, `ingest.extract`, `ingest.jurisdiction`,
  `ingest.batch_extract`, `ingest.batch_jurisdiction`, `ingest.trim`, `command.decide`,
  `command.exit_check`, `mission.run`, `converse.reply`). `instructions` is the shared preamble plus
  the task framing; `question` the specific ask; `context` the labelled blocks (`NOW`,
  `SURFACE_EXTERNAL`, …) in the prompts doc's order. The Core never puts CLI flags, chat roles or
  model names in a request.
- **Validation and repair live behind `ask`** (spec §13.4, §15): an adapter checks a `JsonShape`
  answer against the schema (`_schema.validate(schema, value) -> list[str]`, a small stdlib
  validator covering `type`, `properties`, `required`, `additionalProperties`, `items`, `enum`,
  `const`, `anyOf`/`oneOf`, `$ref` into `$defs`, `minimum`/`maximum`), re-asks **once** with the
  validation error appended (prompts doc §9), and raises `AnswerShapeError(PermanentInferenceError)`
  if the second answer still fails. `OptionsShape` answers must name one option; near misses in
  case/quotes are matched, as the LLM adapter does today. `calls` counts the model calls made.
- Errors: timeouts, 429, 5xx, dropped connections → `TransientInferenceError` (the lane retries);
  anything else → `PermanentInferenceError`.
- `_render.py`: `render_prompt(request) -> str`: instructions, then one `### <LABEL>` section per
  context block, the attachments (text inline; binary as a file reference), the tools, the question,
  and the shape instruction ("Answer with JSON matching this schema: …" / "Answer with exactly one of
  …"). Used by `claude_code` and `openai_compat`.
- `fake.py`: `FakeAgent(script=None, *, clock, default=...)`. `script` maps a task to an answer:
  a JSON-able value, a `str`, an `AskAnswer`, an exception to raise, a callable
  `(AskRequest) -> any of those`, or a list consumed in order (the last item repeats). Unscripted
  tasks get `default(request)`: the built-in neutral answers (gate → `digest` with the first
  offered category; extract → one record per offered category whose `text` is the event type;
  jurisdiction → `observe` each record with confidence 0.6; trim/commander → nothing with a reason;
  exit check → `let_go`; mission → `completed` with a one-line report; text shapes → `"ok"`). Records
  every request in `agent.requests` for assertions. Validates JSON answers against the schema like a
  real adapter (so a test can make it raise `AnswerShapeError` with a bad script).
- `claude_code.py`: `ClaudeCodeAgent(*, model=None, command="claude", clock, timeout=None,
  cwd=None, run=...)`. Runs `claude -p <prompt> --output-format json --no-session-persistence
  --bare --tools "" [--json-schema <schema>] [--model <m>] [--max-budget-usd <x>]` with
  `asyncio.create_subprocess_exec`, the env scrubbed of `CLAUDECODE*`/`CLAUDE_CODE_*` (so it runs
  inside a Claude Code session), `cwd` a private temp dir. Parses the result JSON:
  `structured_output` (JsonShape), `result` (text), `usage` (`input_tokens` + cache tokens,
  `output_tokens`), `total_cost_usd`, `session_id` as `request_id`, model from `modelUsage`.
  `is_error` / non-zero exit → `PermanentInferenceError`; timeout → `TransientInferenceError`. The
  subprocess runner is injectable for tests (no real CLI in `make check`). Binary attachments are
  written to the temp dir and named in the prompt, with `--tools Read --add-dir <dir>` only then.
- `openai_compat.py`: `OpenAIAgent(client: LLMClient, *, clock)` over the existing
  `hyper_agent/adapters/models/llm.py` client: one chat completion (`json_mode` for JsonShape),
  the same re-ask once rule, `LLMTransientError` passes through as transient.
- `replay.py`: `ReplayAgent(cassette, inner=None, *, clock)` with the cassette's record/replay
  semantics; key = sha256 of the canonical request (task, instructions, question, shape, context,
  tools, attachment digests); cassette gains `AskRecord(port="ask", key, task, response: AskPayload)`
  (additive to `cassette.Record`). A replay miss raises `ReplayMiss` (permanent) and logs ERROR.
- `routing.py`: `RoutingAgent(table: Mapping[str, Agent], default: Agent)`: exact task, then the
  longest dotted prefix (`ingest.`), then `default`. Built in `bootstrap` (one table).
- Codex and opencode adapters are follow-ups (noted in the PR).

## 4. Entries, surfaces, primitives, verbs, categories (M2) — `core/surface/`, pure

No I/O, no imports from other core modules or components (an import-linter contract like
`core.memory`'s). Pydantic models (frozen) because entries are stored as state values.

### 4.1 `entry.py`

```python
class Origin(StrEnum): USER="user"; APP="app"; EXTRACTED="extracted"; INFERRED="inferred"
class Tier(StrEnum):   PROFILE="profile"; SITUATION="situation"
class LinkKind(StrEnum): EVIDENCE_FOR="evidence_for"; DERIVED_FROM="derived_from"; ABOUT="about"; CONTRADICTS="contradicts"; PART_OF="part_of"
class Link(BaseModel):      kind: LinkKind; to: str
class Evidence(BaseModel):  event_id: str; at: datetime; summary: str      # a replica
class Lifecycle(BaseModel): state: Literal["active","retired"]="active"; replaced_by: str|None=None; reason: str|None=None
class Times(BaseModel):     first_seen: datetime; last_seen: datetime; last_changed: datetime
class Claim(BaseModel):     text: str; data: dict[str, JsonValue] = {}
class Entry(BaseModel):     entry_id: str; category: str; claim: Claim; origin: Origin; source_app: str|None
                            confidence: float (0..1); tier: Tier; tier_reason: str|None=None; until: datetime|None=None
                            links: tuple[Link,...]=(); lifecycle: Lifecycle=Lifecycle(); times: Times; evidence: tuple[Evidence,...]=()
Entries = dict[str, Entry]   # a working copy of a space's entries by id
```

### 4.2 `primitives.py` — the nine, and the only memory rules

```python
class Actor:  # derived from the event by the Core, never from a model answer
    event_id: str; at: datetime; source_app: str | None; user: bool
def derive_origin(actor, *, from_record: bool, asserted: bool) -> tuple[Origin, str | None]
    # user.* event → (USER, None); app event, record asserted by the app → (APP, actor.source_app);
    # app event, record from content → (EXTRACTED, None); no record (jurisdiction created it) → (INFERRED, None)
create_entry(entries, actor, *, entry_id, category, claim, confidence, tier, until, origin, source_app, links=(), tier_reason=None) -> Entry
set_claim(entries, actor, entry_id, claim) -> Entry
set_confidence(entries, actor, entry_id, value) -> Entry
set_tier(entries, actor, entry_id, tier, reason) -> Entry
set_until(entries, actor, entry_id, until) -> Entry
add_evidence(entries, actor, entry_id, summary) -> Entry        # Evidence(actor.event_id, actor.at, summary); bumps last_seen
add_link(entries, actor, entry_id, kind, to) -> Entry; remove_link(...) -> Entry
retire(entries, actor, entry_id, reason, replaced_by=None) -> Entry
```

Rules (each has a unit test):
1. ids must exist (`UnknownEntry`); a retired entry cannot be changed (`RetiredEntry`), only linked
   to or replaced by a new one.
2. `origin` and `source_app` come from `derive_origin` (the Actor), never from model args.
3. USER and APP origin entries are created with confidence 1.0 whatever was asked.
4. An APP entry's claim, confidence, lifecycle and `until`: changed only by an actor whose
   `source_app` is the entry's `source_app`, or by the user (`NotAuthorized`). A USER entry: only by
   the user. Links and evidence may be added by anyone.
5. `until` only on situations (`InvalidValue` on a profile entry); confidence in [0, 1].
6. `add_link` requires `to` to exist; a link is never duplicated.
7. Every change stamps `times.last_changed` (evidence stamps `last_seen`).

### 4.3 `verbs.py` — verbs as data over the primitives

```python
class ArgSpec(BaseModel): name: str; type: Literal["entry_id","record","string","number","object","time","tier","links","category"]; required: bool=True; description: str
class Effect(BaseModel):  primitive: str; args: dict[str, JsonValue]   # "$name" binds a verb arg; "$new" the entry created earlier in this verb; "$record.text", "$record.data", "$record.category"
class Verb(BaseModel):    name: str; description: str; args: tuple[ArgSpec,...]; preconditions: tuple[str,...]; effects: tuple[Effect,...]; namespace: str|None=None
class VerbApplication(BaseModel): verb: str; args: dict[str, JsonValue]; reason: str = ""
class Applied: verb; created: tuple[str,...]; changed: tuple[str,...]; reason
class Dropped: verb; reason   # invalid: unknown verb, missing/ill-typed arg, precondition or primitive rule failed
def render_verbs(verbs: Iterable[Verb]) -> list[dict]      # the VERBS block
def apply_verb(entries, actor, verb, application, *, records: Sequence[ExtractRecord], ids, derive=derive_origin) -> Applied | Dropped
```

Built-in nine (names fixed; args in the model's words):

| Verb | Args | Effects |
|---|---|---|
| `observe` | `record` (index into RECORDS), `confidence`, optional `category`, `text`, `data`, `tier`, `tier_reason`, `until`, `links` | `create_entry` from the record, `add_evidence` |
| `reinforce` | `entry`, optional `record`, `summary`, `confidence`, `until` | `add_evidence`, optional `set_confidence`, optional `set_until` |
| `replace` | `entry`, `text`, optional `data`, `record`, `until` | `set_claim`, `add_evidence`, optional `set_until` |
| `supersede` | `entry`, `text`, `confidence`, optional `data`, `category`, `tier`, `until`, `record` | `create_entry`, `retire` X (`replaced_by=$new`), `add_link($new, derived_from, X)` |
| `contradict` | `entry`, `text`, `confidence`, optional `data`, `record`, `until` | `create_entry`, `add_link` both ways `contradicts` |
| `promote` | `entry`, `confidence`, optional `tier`, `reason` | `set_confidence`, optional `set_tier` |
| `link` | `entry`, `kind`, `to` | `add_link` |
| `resolve` | `entry`, `reason` | `retire` |
| `deactivate` | `entry`, `reason` | `retire` |

A verb created from a record derives its origin with `from_record=True`, `asserted=record.asserted`;
one without a record is INFERRED. Preconditions are strings the engine knows: `active:$entry`,
`exists:$to`, `situation:$entry`. Suite verbs use the same JSON shape (M3).

### 4.4 `categories.py`

```python
class Category(BaseModel): name: str; description: str; identity_hint: tuple[str,...]; default_tier: Tier|None; data_fields: tuple[str,...]=(); extraction_hints: str=""; threshold: float|None=None; own_call: bool=False; namespace: str|None=None
BUILTIN_CATEGORIES: tuple[Category,...]   # the ten of spec §7.3, descriptions verbatim; `fact` has default_tier=None (per entry; falls back to situation)
def render_categories(categories, *, full: bool) -> list[dict]   # names + one line (gate) or full descriptions (extract, jurisdiction)
```

### 4.5 `render.py` and `size.py`

```python
DEFAULT_THRESHOLD = 0.5
class OpenWorkItem: kind: Literal["command","dispatch","plan"]; id: str; title: str; status: str; answer: JsonValue|None; since: datetime
def split(entries: Iterable[Entry], thresholds: Mapping[str, float]) -> tuple[list[Entry], list[Entry]]  # (external, internal); active only; per-category threshold or default
def render_entry(entry: Entry, open_work: Sequence[OpenWorkItem] = ()) -> dict   # id, category, text, data, origin, confidence, tier, until, links, open_work, evidence_count, first_seen, last_seen, last_changed — NEVER the evidence list
def render_surface(entries: Sequence[Entry], open_work: Mapping[str, Sequence[OpenWorkItem]]) -> str   # JSON text
def estimate_tokens(text: str) -> int    # ceil(len(text) / 4)
```

A test asserts no rendered output contains any evidence summary or event id (rule 6).

## 5. Plug-ins (M3) — `core/plugins/`

State records in `SYSTEM_SPACE` (like manifests): `plugins/categories/<name>`,
`plugins/verbs/<name>`, `plugins/usage/<app>`, `plugins/guide`. Value:

```json
{"kind": "category|verb|usage|guide", "name": "health.meal", "namespace": "health", "version": 3,
 "body": {...Category / Verb / {"text": "..."}...}, "registered_by": "health", "history": [{"version": 1, "at": "..."}]}
```

- `records.py`: keys, `PluginRecord` model, `plugin_version_ref(kind, name, version) -> "plugin:<kind>/<name>@<version>"`.
- `validate.py`: `problems(kind, name, body, *, existing, registered_by) -> list[str]`: categories
  and verbs must be namespaced `<app>.<name>` with `<app>` matching `registered_by`; a name equal to
  a built-in or inside another app's namespace is rejected (extension only, never overwrite); a
  verb's effects may name only the nine primitives; usage is per app (`name == app`); the guide is
  one record (`registered_by` may be `"config"` from bootstrap).
- `registry.py`: `PluginRegistry(state: StateReader)`, read from state **on every call** (no
  cache): `categories() -> dict[str, Category]` (built-ins + plug-ins), `verbs()`, `usage() ->
  dict[app, str]`, `guide() -> str`, `versions() -> tuple[str, ...]` (the refs of every plug-in in
  force, cited in each decision's basis).
- Writing: `Committer.register_plugin(kind, name, body, *, registered_by) -> StateRecord` (seam,
  §9) bumps `version`, appends to `history`, and writes a `plugin_version` skeleton node
  (`skeleton/nodes/plugin:<kind>/<name>@<v>` in `SYSTEM_SPACE`) in the same commit.
  `EpistemicCoreV0.register_plugin(...)` exposes it; `bootstrap --plugins <dir>` loads
  `*.json` (categories/verbs/usage) and `guide.md` at startup; the demo route
  `PUT /_demo/plugins/{kind}/{name}` (M11) registers one at runtime.

## 6. Skeleton and explain (M4) — `core/skeleton/`

```python
class NodeKind(StrEnum):
    EVENT, ENTRY, DECISION, COMMAND, OUTCOME, MISSION, PLUGIN_VERSION


class SkeletonLink(BaseModel):
    kind: str
    to: str


class Node(BaseModel):
    node_id: str
    kind: NodeKind
    summary: str
    at: datetime
    links: tuple[SkeletonLink, ...] = ()
    refs: dict[str, str] = {}
```

- Key `skeleton/nodes/<node_id>`; `node_id` is the thing's own id (message id, entry id, decision
  id, command id, outcome message id, dispatch id, plug-in version ref). Link kinds (from → to):
  `caused` (event → decision), `produced` (decision → entry | command | mission | plan),
  `evidence` (entry → event), `about` (command | mission → entry), `answered` (outcome → command),
  `reported` (mission → event), `used` (decision → plugin_version), `replaced` (entry → entry),
  `contradicts`, `derived_from`, `part_of`.
- `nodes.py`: builders `event_node(message, summary)`, `entry_node(entry)`, `decision_node(...)`,
  `command_node(...)`, `outcome_node(...)`, `mission_node(...)`, `plugin_node(...)`, and
  `merge(existing: Node | None, new: Node) -> Node` (links accumulate, summary refreshes; nothing is
  ever deleted). `links.py`: `Delta` builders for a set of nodes (`skeleton_deltas(nodes)`).
- Raw pointers: `pointed_events(entries) -> set[str]` (evidence of entries on either surface);
  v0 tracks, deletes nothing (spec §11).
- `explain.py`: `async def explain(state, space, decision_id) -> Explanation | None`: the stored
  decision's rationale and basis (as today) plus **`summary`** (one readable paragraph: what woke it,
  what it decided, what it relied on, what it issued, which plug-in versions were in force) and
  **`steps`** (`ExplainStep(kind, ref, summary)` walked from the decision node's links, one hop).
  Contract (additive, `contracts/CHANGELOG.md` Unreleased, `docs/contract.md` §7):
  `Explanation.summary: str | None = None`, `Explanation.steps: list[ExplainStep] = []`.

Every v0 commit that changes something writes its skeleton nodes in the **same** commit (rule 7).

## 7. The Ingestor (M5, M6, M10) — `core/ingestor/`

```python
class Cost: calls: int; input_tokens: int; output_tokens: int; cost_usd: float      # summed per decision
class SurfaceProposal:   # what one Ingestor run wants committed; the facade commits it
    deltas: tuple[Delta,...]            # surface/entries/*, skeleton/nodes/*, (metrics/*)
    rationale: str; basis: tuple[BasisRef,...]; cost: Cost
    changed: tuple[str,...]             # entry ids created/changed/retired
    external_changed: bool              # any change visible on the external surface (before or after)
    skipped: str | None                 # set when a stage failed for good (recorded, nothing applied)
class Ingestor:
    def __init__(self, state: StateReader, agent: Agent, registry: PluginRegistry, *, clock, ids, threshold=0.5)
    async def ingest(self, space, message: Message, *, skip_gate: bool) -> SurfaceProposal
    async def ingest_chunk(self, space, messages: Sequence[Message], *, import_id) -> SurfaceProposal     # M6
    async def trim(self, space, *, measured: int, threshold: int) -> SurfaceProposal                      # M10
    async def let_go(self, space, entry_id, reason) -> SurfaceProposal                                    # exit check "let_go"
```

- Stages, each one `ask` with the prompts doc's framing, context blocks and answer shape (Pydantic
  answer models in `answers.py`; `JsonShape(schema=Model.model_json_schema())`): gate
  (`ingest.gate`) → extract (`ingest.extract`; a non-empty `other_categories` runs one second pass)
  → jurisdiction (`ingest.jurisdiction`). The surface blocks come from `render.py` over the space's
  active entries (`state.list(space, prefix="surface/entries/")`) and the open work records
  (`surface/work/`). `NOW` is the clock.
- `skip_gate` is decided by the facade (rule 1): `user.*`, `command.outcome`,
  `ppma.mission_reported`, `import.item` and batch members; those go to extract with all categories.
- Noise: the proposal has no entry deltas; the event's skeleton node carries the gate's reason;
  rationale `noise: <reason>`.
- Extract records (`answers.ExtractRecord`): `category`, `text`, `data`, `asserted: bool = False`
  (§12 deviation 1), `event_id` (batch only).
- Jurisdiction applies each `VerbApplication` with `apply_verb` on a working copy; a `Dropped`
  application is listed in the rationale (`dropped <verb>: <reason>`) and the rest still apply.
  `deviations` lines go into the rationale. Then the fixed rule 2 fallback: a `user.request` that
  left no active entry with evidence from this event gets an `episode` situation entry
  (`User asked: <text>`, origin user, confidence 1, `until` now + 24 h).
- A stage whose `ask` raises `AnswerShapeError` (after the adapter's one re-ask) or any permanent
  error returns a proposal with `skipped` set and the failure in the rationale; the facade records
  it as a NOOP decision plus `ppma.trigger_failed` (existing `record_failure`) and continues. A
  `TransientInferenceError` propagates (the lane retries).
- Batch (M6, `batch.py` + pure `surface/chunking.py`): `chunk(messages, *, target_chars=60_000)
  -> list[list[Message]]`: sort by `occurred_at`; pack whole UTC days while the rendered size fits;
  split a day only when it alone exceeds the target; never cut an event (an oversized event is its
  own chunk). Per chunk: `ingest.batch_extract` (all categories) then `ingest.batch_jurisdiction`
  over both surfaces as they stand, one proposal per chunk (the facade commits between chunks).
- Trim (M10, `trim.py`): the `ingest.trim` ask with `VERBS`, the size and threshold; same apply path.
  `surface/size.py` (pure): `measure(rendered_external, rendered_internal) -> int` tokens.

## 8. The Commander (M7, M8) — `core/commander/`

```python
class WokeBy(BaseModel): kind: Literal["surface_change","answer","outcome","plan_step","until","batch_finished","user_request"]; refs: tuple[str,...]; text: str   # rendered WOKE_BY block
class PlanOp(BaseModel): op: Literal["install","amend","stop"]; plan_id: str; about: tuple[str,...]=(); ends: datetime|None=None; steps: tuple[Step,...]=()
class CommandProposal:
    review: str; commands: tuple[CommandDraft,...]; unmet: tuple[str,...]; dispatch: DispatchRequest|None
    plans: tuple[PlanOp,...]; silence: str|None; basis: tuple[BasisRef,...]; cost: Cost
    relied_on: tuple[tuple[str,int],...]      # (entry id, state version read) for the §15 check
    skipped: str|None
class Commander:
    def __init__(self, state, agent, registry, *, clock, ids, expiry: ExpiryPolicy)
    async def wake(self, space, woke_by: WokeBy) -> CommandProposal          # one ask: command.decide
    async def exit_check(self, space, entry_id) -> ExitVerdict               # command.exit_check: keep(until) | act | let_go
    async def effect_step(self, space, plan: Plan, step: Step, at: datetime) -> CommandProposal   # no model call
```

- The call (`call.py`): context `NOW`, `SURFACE_EXTERNAL`, `WOKE_BY`, `OPEN_WORK`, `TOOLS`, `GUIDE`.
  `tools.py` renders `TOOLS` from the registered manifests (`apps/<app>/manifest` in
  `SYSTEM_SPACE`): per app its tools with argument schemas plus the app's usage instructions
  (plug-in), and the standard `ui.*` commands (`ui.notify`, `ui.ask`, `ui.deliver_brief`) for every
  app. Answer model `answers.CommanderAnswer` = prompts doc §5 verbatim.
- Each answered command: `(target, type)` must be a declared manifest tool or a standard
  command for a registered app; otherwise it is an **unmet capability** (kept in `unmet`, cited in
  the decision basis as `BasisRef("unmet", "<target>.<type>", reason)`), and the other commands still
  issue (rule 9). A command becomes `CommandDraft(target, type, args, confidence=<model's>,
  calibrated=False, rationale=reason, expires_at=<model's or None>, about=about)`. The facade
  calibrates (`FixedCalibrator`, rule 8) and fills missing deadlines (`ExpiryPolicy`), and withholds
  commands already past their deadline (rule 9), as `EpistemicCore` does today.
- `dispatch` → `DispatchRequest(title=goal[:60], goal, completion_criteria=(), context=(ContextItem("context", context),), budget=Budget(max_wall_seconds=…), tool_scope=tools, deadline, sources=about)`.
- `about` binding is the item-grain provenance: the decision basis cites each `about` entry as
  `BasisRef("memory", entry_id)`; the command's work record carries `about`.
- Rule 2 fallback: a wake whose `woke_by.kind == "user_request"` (or whose causes include a
  `user.request` event) that yields no `ui.*` command to the requesting app gets a core
  `ui.notify` acknowledgement draft (gated and calibrated like any command).
- `exit_check.py`: the prompts doc §6 ask; `ExitVerdict(verdict, until, reason)`.
- Cost: every ask's usage is summed into `cost`; the facade records it as
  `BasisRef("cost", "calls=<n> in=<tokens> out=<tokens> usd=<x>")`.

### 8.1 Plans (M8, `plans.py`)

```python
class Step(BaseModel):  step_id: str; kind: Literal["effect","review"]; at: datetime|None=None; every: str|None=None (ISO 8601 duration); from_: datetime|None (alias "from"); until: datetime|None=None; command: StepCommand|None=None; question: str|None=None
class Plan(BaseModel):  plan_id: str; version: int; about: tuple[str,...]; ends: datetime|None; steps: tuple[Step,...]; status: Literal["active","stopped","ended"]; installed_by: str; installed_at: datetime; updated_at: datetime
def parse_duration(text) -> timedelta           # PnDTnHnMnS subset
def next_occurrence(step, *, after: datetime) -> datetime | None
def install(plan, *, now) -> tuple[Delta,...]   # surface/plans/<id> + one pending timer per step's first occurrence (+ plan_end)
def amend(plan, op, *, now) -> tuple[Delta,...] # version+1, steps replaced, pending timers of the old version marked "discarded", new timers
def stop(plan, *, now) -> tuple[Delta,...]      # status stopped, pending timers discarded
def fire(plan, step, at, *, now) -> Fired        # the effect command (pre-approved) or the review question, plus the next occurrence's timer delta
```

Timer records use the Runtime's existing shape (`scheduler/timers/<id>`: `timer_id`, `due_at`,
`status`, `payload`); ids `plan:<plan_id>:<step_id>:<occurrence>`; payload
`{"kind": "plan_step", "plan_id", "plan_version", "step_id", "at"}`, `{"kind": "plan_end", "plan_id", "plan_version"}`,
`{"kind": "until", "entry_id"}` (M7 exit check), `{"kind": "import_idle", "import_id"}` (M6). A fired
timer whose `plan_version` is not the plan's current version, or whose plan is not `active`, is a
stale NOOP (rule 10) and the timer record is marked `discarded`.

## 9. The facade and the seams (M11, plus small additive changes landed early)

### 9.1 `core/v0.py` — `EpistemicCoreV0`

Duck-types `EpistemicCore` (the `Core` Protocol in `core/core.py`): `ingest`, `hold_inbound`,
`release_inbound`, `held_inbound`, `register_manifest`, `register_plugin`, `handle`,
`record_failure`, `dispatch_status`. Commits only through the `Committer`.

Constructor: `EpistemicCoreV0(committer, state, ingestor, commander, registry, *, calibrator, expiry, clock, ids, horizon=None, trim_threshold=64_000)`.

Locks per space: `ingest_lock` (Ingestor runs sequentially; also `until` checks and trims, since
they change entries) and `command_lock` (one wake at a time; triggers arriving during a wake are
coalesced: their diff is added to a pending set, they return a NOOP "coalesced into the next
wake", and the running wake loops once more if the set is non-empty).

`handle(trigger, profile)`:

| Trigger | Does |
|---|---|
| `EventTrigger` `import.started` | writes `imports/<import_id>` open (+ `import_idle` timer); NOOP |
| `EventTrigger` with `correlation_id` of an open import (not `import.finished`) | adds the id to `imports/<id>.members`, re-arms the idle timer; NOOP ("held for batch intake") |
| `EventTrigger` `import.finished` / `TimerTrigger import_idle` | batch intake (§7): chunks, one `committer.apply` per chunk (decision kind UPDATE_STATE), `ppma.import_progress` after each, `ppma.import_finished` at the end; the returned decision writes `imports/<id>` closed and `surface/batch/<id>` (the Runtime's surface-changed trigger carries it → wake `batch_finished`) |
| `EventTrigger` `command.outcome` | under `ingest_lock`: label delta (as today), `surface/work/<command_id>` → `answered` with the outcome's `result`/`status`; then `ingestor.ingest(skip_gate=True)`; one commit |
| other `EventTrigger` | under `ingest_lock`: `ingestor.ingest(skip_gate=<rule 1>)`; commit (`apply`) → then size check: above the threshold → `ppma.surface_oversize` (emit) + one `ingestor.trim` commit (its deltas are appended to the returned decision's deltas so the Runtime sees them) |
| `UserMessageTrigger` | `converse.reply` ask over the external surface; NOOP with `reply` |
| `TimerTrigger command_expiry` | label `no_outcome` (as today) + `surface/work/<id>` settled; commit |
| `TimerTrigger plan_step` | under `command_lock`: stale check; effect → calibrated command commit + next timer; review → `commander.wake(plan_step)` |
| `TimerTrigger plan_end` | plan `ended`, pending timers discarded |
| `TimerTrigger until` | under `ingest_lock`: `commander.exit_check`; keep → `set_until` delta + new timer; let_go → `ingestor.let_go`; act → then a wake under `command_lock` |
| `SurfaceChangedTrigger` | decides whether a wake is due from the diff: an entry change that touches the external surface (before or after), a `surface/work/*` record newly `answered`/`settled`, or a `surface/batch/*` key → `commander.wake(woke_by)`; otherwise NOOP without a model call. Before committing, re-reads the `relied_on` entries' versions; if one changed, reruns (max 3), else commits via `apply` with calibrated confidences, work records (`surface/work/<command_id>` for each issued command, `surface/work/<dispatch_id>` for a dispatch) and plan deltas |
| `DispatchResultTrigger` | `dispatch_status` → completed/failed; `committer.emit(space, "ppma.mission_reported", {dispatch_id, outcome, report, evidence, proposed})`; `ingestor.ingest(that message, skip_gate=True)` + `surface/work/<dispatch_id>` answered with the report and proposals; commit (→ wake `outcome`) |

Decision records carry the usual fields plus `basis` entries of kinds `event`, `memory` (entry
ids), `plugin` (version refs), `unmet`, `cost`, `timer`, `dispatch`. `record_failure` is reused for
rule 11 (a permanent stage failure never escapes `handle`; the lane's retry/failure path is kept
for transient errors).

### 9.2 Seams in existing modules (additive; legacy behaviour unchanged)

- `core/core.py`: `class Core(Protocol)` with the methods above; `Runtime`, `Doorbell`,
  `DispatchRunner`, `DemoActivity`, `api.app` and `bootstrap` type against it. `EpistemicCore`
  gains a `register_plugin` that raises `NotImplementedError("legacy core has no plug-ins")`.
- `core/triggers.py`: `SURFACE_TRIGGER_PREFIXES = ("surface/hubs/", "surface/entries/", "surface/work/", "surface/batch/")`;
  `runtime/service.py` uses it where it tested `surface/hubs/` (legacy writes only `surface/hubs/`
  there, so the fixture take is unchanged).
- `runtime/service.py`: `start()` also refreshes the scheduler for every space listed under
  `spaces/` in `SYSTEM_SPACE` (written by v0 commits; legacy writes none).
- `core/commit.py`: public `command_id(decision_id, index)` (today `_command_id`);
  `emit(space, type_, payload, *, target=None, causation_id=None, correlation_id=None) -> LedgerEntry`
  (a PPMA-originated ledger event, observed like the others); `register_plugin(...)` (§5);
  `apply` writes `about` into `commands/<id>` from `CommandDraft.about: tuple[str, ...] = ()` (new
  optional field) and, when the decision carries `work_records`, those `surface/work/*` deltas;
  on a space's first v0 commit, `spaces/<space>` in `SYSTEM_SPACE`.
- `core/decisions.py`: `CommandDraft.about: tuple[str, ...] = ()`.
- `runtime/demo/tap.py`: `surface/entries/<id>` changes render as `memory` entries (`view:
  "about_me"`, `statement_id: <entry id>`, `op: added|updated|retired`, `text`, `confidence`,
  `origin`); `surface/plans/*` as `timer`-like `plan` entries; `surface/work/*` ignored.
- `core/views_v0.py`: `ViewsV0(Views)`: `memory_views` lists `about_me`; `memory_view("about_me")`
  renders the external surface (statement id = entry id, text = claim text, origin
  user→`user`, app→`app`, else `inferred`, confidence; `updated_at` = `last_changed`); `explanation`
  via `skeleton.explain`.
- `bootstrap`: `_wire(..., core="legacy"|"v0", agent: Agent | None)`; v0 wires `Router(AttendGate)`
  (the gate is in the Ingestor), `Runtime(state=state)` (scheduler on in every profile),
  `harness=AskHarness(agent)`, `ViewsV0`; `build(profile, core=..., agent=..., agent_model=..., plugins=...)`;
  `cli.py`: `--core {legacy,v0}` (default legacy), `--agent {fake,claude-code,openai}` (default
  `fake`; `openai` uses the `PPMA_LLM_*` env), `--agent-model`, `--plugins <dir>`.
  `--inference record|replay` with v0 wraps the agent in `ReplayAgent`.

## 10. Missions (M9) — `hyper_agent/adapters/harnesses/ask.py`

`AskHarness(agent: Agent, *, clock)` implements `Harness`: `run(envelope)` → one `ask` with
`task="mission.run"`, context = goal, context items, deadline; `tools` = the envelope's
`tool_scope` rendered as `ToolSpec`s (from the manifests the facade put into the context);
`budget` from the envelope; answer shape = prompts doc §8. Returns `DispatchResult(outcome, report,
evidence, artifacts=(), log, proposed_delta={"commands": [...], "plan": {...}})`. A shape failure or
error → `FAILED` with the reason in `log`, never an exception (the worker also guards). The
`authorized_scope` rule language is not used.

## 11. Verification (spec §17)

- Unit tests per module (every primitive rule, verbs, categories, render/size, chunking, plans,
  plug-in validation, skeleton/explain, each adapter with an injected runner/transport).
- `tests/api/test_v0_system.py`: the real API on `--core v0` with a scripted `FakeAgent`
  (`bootstrap.build("fake", core="v0", agent=FakeAgent(script))`): events → entries on the right
  surface; the Commander issues commands that reach `/stream`; a plan installs, its effect step
  fires on the scheduler and its outcome returns; a dispatch runs through `AskHarness` and its
  report comes back; `explain` reads well; an import session runs batch intake and emits
  `ppma.import_finished`.
- `tests/api/test_v0_rules.py`: one test per §14 rule whose fake answer tries to break it (rule
  11: malformed answers, a timeout, an unknown tool, a failed mission, an oversize surface).
- `tests/live/test_v0_live.py` (`@pytest.mark.live`): the same system flows on `ClaudeCodeAgent`;
  prints calls, tokens and wall time per test.
- `--core legacy`: `make check` and `make scenarios` unchanged.

## 12. Deviations from the spec (so far) and why

1. **Extract records carry `asserted`** (prompts doc §2 shape gains one boolean). The spec says
   `origin: app` is "what an app reported about itself", derived from the event's real source,
   never claimed by the model. The Core cannot tell mechanically whether a record is the app's own
   record (a logged meal, a goal it holds) or content the app carries (a mail body, a document), so
   extract says which; the Core still derives the origin from the event's source and only ever
   grants `app` to a record of that app's own event. A `user.*` event is `user` whatever the flag.
2. **USER entries are protected like APP entries** (§7.1 names only `app`): only the user changes
   what the user stated; the model may contradict or supersede with a new entry.
3. **The mission report enters the Ingestor as a PPMA-internal ledger event**
   (`ppma.mission_reported`, appended by the Committer), not through the HTTP doorbell, which
   rejects PPMA-sourced messages by contract. Same path through the Ingestor and the Commander.
4. **Surface size is estimated** as `ceil(chars / 4)` tokens; the threshold stays 64k "tokens".
5. **Plug-in registration surface**: `--plugins <dir>` at startup and the demo-only
   `PUT /_demo/plugins/{kind}/{name}`; the bridge path comes later (#137).
6. **Coalescing and the relied-on check** are implemented with two per-space locks (intake,
   command) and a re-read of the `relied_on` entries' versions before commit (≤3 reruns), not with
   the store's `expected_version` (which would discard a wake on any change, against §15).

## 13. Milestone order and parallelism

| Wave | Milestones | Depends on |
|---|---|---|
| 1 | M1 (`ask`), M2 (surface), M6a (`import.*` contract) | this plan |
| 2 | M3 (plug-ins), M4 (skeleton, explain), seams §9.2 | M2 |
| 3 | M5 + M6b + M10 (Ingestor, batch, trim), M7 + M8 (Commander, plans) | waves 1–2 |
| 4 | M9 (missions), M11 (facade, bootstrap, CLI, views, tap, demo routes), system and rule tests | wave 3 |
| 5 | review, docs (spec deviations, ARCHITECTURE.md, AGENTS.md §2, contract.md), live tests, PR | wave 4 |
