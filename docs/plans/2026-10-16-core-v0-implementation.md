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
src/ppma/core/commander/                       M7  answers.py, prompts.py, wakes.py, work.py, call.py, tools.py,
                                                   plans.py, plan_timers.py, plan_ops.py (M8), exit_check.py,
                                                   assemble.py, proposal.py, commander.py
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
- `routing.py`: `RoutingAgent(table: Mapping[str, Agent], default: Agent)`: `"<task>@<media>"`
  (media class derived from the attachments' mime types: `image`, `pdf`, `text`; omitted when
  there are none), then the exact task, then the longest dotted prefix (`ingest.`), then
  `default`. Built in `bootstrap` (one table). A multi-modal event is therefore routed to an
  agent that can read it by configuration, not by a Core rule (spec §13.3).
- `_media.py` (wave 2, M1b): `resolve_attachments(request) -> AskRequest` turns `data:` URIs into
  bytes and leaves other schemes as named references; the real adapters call it first.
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
    event_id: str; at: datetime; source_app: str | None; user: bool; core: bool = False
    # core=True is the Core acting on its own (an until timer, a trimming pass): event_id is the
    # trigger ref ("timer:<id>", the surface_oversize message id)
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
4. An APP entry's claim and confidence: changed only by an actor whose `source_app` is the
   entry's `source_app`, or by the user (`NotAuthorized`). A USER entry's claim and confidence:
   only by the user. `retire` (with a reason) and `set_until` on a **situation** are also allowed
   to the Core actor (`core=True`), whatever the origin: letting go retires attention, not truth
   (spec §9). Links and evidence may be added by anyone.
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
class Category(BaseModel): name: str; description: str; identity_hint: tuple[str,...]; default_tier: Tier|None; data_fields: tuple[str,...]=(); extraction_hints: str=""; threshold: float|None=None; namespace: str|None=None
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
    EVENT, ENTRY, DECISION, COMMAND, OUTCOME, MISSION, PLAN, PLUGIN_VERSION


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
  id, command id, outcome message id, dispatch id, plan id, plug-in version ref); a PLAN node's
  summary is refreshed on each version (`refs={"version": n}`). Link kinds (from → to):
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
class WakeNote(BaseModel): kinds: tuple[str,...]; refs: tuple[str,...]; at: datetime   # the surface/wake/<decision_id> record
class SurfaceProposal:   # what one Ingestor run wants committed; the facade commits it
    deltas: tuple[Delta,...]            # surface/entries/*, skeleton/nodes/*, scheduler/timers/until:*, surface/wake/*
    rationale: str; basis: tuple[BasisRef,...]; cost: Cost
    changed: tuple[str,...]             # entry ids created/changed/retired
    external_changed: bool              # a change visible on the external surface (before or after)
    wake: WakeNote | None               # set when the Commander should wake (external change, user request)
    skipped: str | None                 # set when a stage failed for good (recorded, nothing applied)
class Ingestor:
    def __init__(self, state: StateReader, agent: Agent, registry: PluginRegistry, *, clock, ids, threshold=0.5)
    async def ingest(self, space, message: Message, *, skip_gate: bool, decision_id: str) -> SurfaceProposal
    async def ingest_chunk(self, space, messages: Sequence[Message], *, import_id, decision_id) -> SurfaceProposal   # M6
    async def trim(self, space, *, measured: int, threshold: int, decision_id) -> SurfaceProposal                  # M10
    async def let_go(self, space, entry_id, reason, *, decision_id) -> SurfaceProposal                               # exit check "let_go"
    async def keep(self, space, entry_id, until, reason, *, decision_id) -> SurfaceProposal                          # exit check "keep"
    async def reapply(self, proposal, *, fresh: Entries) -> SurfaceProposal   # same verb applications on a fresh working copy (no model call); used on a commit conflict
```

- Stages, each one `ask` with the prompts doc's framing, context blocks and answer shape (Pydantic
  answer models in `answers.py`; `JsonShape(schema=Model.model_json_schema())`): gate
  (`ingest.gate`) → extract (`ingest.extract`; a non-empty `other_categories` runs one second pass)
  → jurisdiction (`ingest.jurisdiction`). The surface blocks come from `render.py` over the space's
  active entries (`state.list(space, prefix="surface/entries/")`) and the open work records
  (`surface/work/`). `NOW` is the clock. The `Actor` for the primitives is derived from the message
  (`user.*` → `user=True`; an app event → `source_app`); `let_go`, `keep` and `trim` use the Core
  actor (`Actor(core=True)`, §4.2).
- Attachments: every `ResourceRef` of the event becomes `Attachment(name=title or uri, mime_type,
  uri=uri)` on the gate and extract requests; the adapter layer resolves `data:` URIs to bytes and
  leaves other schemes as named references (plan §3, `_media.py`). `import.item` carries its
  material the same way.
- `skip_gate` is decided by the facade (rule 1): `user.*`, `command.outcome`,
  `ppma.mission_reported` and import members (§6.5) go to extract with all categories.
- Noise: the proposal has no entry deltas; the event's skeleton node carries the gate's reason;
  rationale `noise: <reason>`.
- Extract records (`ExtractRecord` in `core/surface/verbs.py`): `category`, `text`, `data`,
  `asserted: bool = False` (§12 deviation 1; the prompts doc §2 names it), `event_id` (batch only).
- Jurisdiction applies each `VerbApplication` with `apply_verb` on a working copy; a `Dropped`
  application is listed in the rationale (`dropped <verb>: <reason>`) and the rest still apply.
  `deviations` lines go into the rationale. Then the fixed rule 2 fallback: a `user.request` that
  left no active entry with evidence from this event gets an `episode` situation entry
  (`User asked: <text>`, origin user, confidence 1, `until` now + 24 h).
- **`until` timers.** Every proposal whose changes set or move a situation's `until` includes, in
  the same commit, the delta `scheduler/timers/until:<entry_id>` = `{"timer_id": "until:<entry_id>",
  "due_at": <until>, "status": "pending", "payload": {"kind": "until", "entry_id": <id>}}` (the
  same key again moves it: a new version, which the scheduler re-arms). Retiring an entry (any
  verb, `let_go`, trim) rewrites that record with `status: "discarded"` when it exists. A fired
  `until` timer whose entry is retired, or whose entry's `until` now lies after the timer's
  `due_at`, is stale (§9.1).
- **Wake records.** When a proposal changes the external surface (an entry created, changed or
  retired on it, or crossing the threshold) or comes from a `user.request`, it includes
  `surface/wake/<decision_id>` = `WakeNote` (kinds ⊆ {`surface_change`, `user_request`}, refs = the
  entry ids and the event id). The Commander reads every `surface/wake/*` record of the space,
  renders `WOKE_BY` from them and deletes the ones it read in its own commit; coalescing and
  restart recovery follow from state (§9.1), not from an in-memory set.
- A stage whose `ask` raises `AnswerShapeError` (after the adapter's one re-ask) or any permanent
  error returns a proposal with `skipped` set and the failure in the rationale; the facade records
  it as a NOOP decision plus `ppma.trigger_failed` (existing `record_failure`) and continues. A
  `TransientInferenceError` propagates (the lane retries the whole `handle`; §9.1 says why that is
  safe).
- Batch (M6, `batch.py` + pure `surface/chunking.py`): `chunk(messages, *, target_chars=60_000)
  -> list[list[Message]]`: sort by `occurred_at`; pack whole UTC days while the rendered size fits;
  split a day only when it alone exceeds the target; never cut an event (an oversized event is its
  own chunk). The facade computes the chunk list **once**, stores it in `imports/<id>.chunks` (lists
  of message ids) with `chunks_done = 0`, and commits one proposal per chunk; each chunk's commit
  also writes `chunks_done`, so a lane retry resumes at the first unfinished chunk instead of
  re-ingesting earlier ones. Per chunk: `ingest.batch_extract` (all categories) then
  `ingest.batch_jurisdiction` over both surfaces as they stand. A chunk whose stage fails
  permanently is recorded (NOOP + `ppma.trigger_failed`, `skipped` proposal), appended to
  `imports/<id>.failures`, and the loop continues; only a transient error propagates.
- Trim (M10, `trim.py`): the `ingest.trim` ask with `VERBS`, the size and threshold; same apply
  path; its own decision with `BasisRef("size", "before=<tokens> after=<tokens> threshold=<n>")`.
  `surface/size.py` (pure): `measure(rendered_external, rendered_internal) -> int` tokens.

## 8. The Commander (M7, M8) — `core/commander/`

```python
class WokeBy(BaseModel): kinds: tuple[str,...]; refs: tuple[str,...]; text: str   # rendered WOKE_BY block; kinds ⊆ {surface_change, user_request, answer, outcome, mission_report, plan_step, until, batch_finished}
class PlanOp(BaseModel): op: Literal["install","amend","stop"]; plan_id: str; about: tuple[str,...]=(); ends: datetime|None=None; steps: tuple[Step,...]=()
class CommandProposal:
    review: str; commands: tuple[CommandDraft,...]; unmet: tuple[str,...]; dispatch: DispatchRequest|None
    plans: tuple[PlanOp,...]; silence: str|None; basis: tuple[BasisRef,...]; cost: Cost
    relied_on: tuple[str,...]              # keys whose version the facade re-checks before commit (§9.1)
    skipped: str|None
class Commander:
    def __init__(self, state, agent, registry, *, clock, ids, expiry: ExpiryPolicy, mission_seconds: int = 600)
    async def wake(self, space, woke_by: WokeBy) -> CommandProposal          # one ask: command.decide
    async def exit_check(self, space, entry_id) -> ExitVerdict               # command.exit_check: keep(until) | act | let_go
    def effect_step(self, plan: Plan, step: Step, at: datetime) -> CommandDraft   # no model call
```

- The call (`call.py`): context `NOW`, `SURFACE_EXTERNAL`, `WOKE_BY`, `OPEN_WORK`, `TOOLS`, `GUIDE`.
  `tools.py` renders `TOOLS` from the registered manifests (`apps/<app>/manifest` in
  `SYSTEM_SPACE`): per app its tools with argument schemas plus the app's usage instructions
  (plug-in), and the standard `ui.*` commands (`ui.notify`, `ui.ask`, `ui.deliver_brief`) for every
  app. Answer model `answers.CommanderAnswer` = prompts doc §5 verbatim.
- **Per-command validation, never a whole-decision gate** (`tools.py`; the legacy
  `Gate.check_commands` is not used): an unknown `(target, type)` (no manifest for the app, or a
  type that is neither one of its declared tools nor a standard command) is an **unmet
  capability**: kept in `unmet`, cited in the basis as `BasisRef("unmet", "<target>.<type>",
  reason)`, and the other commands still issue (rule 9). A standard `ui.*`/`resources.*` command
  whose args fail its `STANDARD_TYPES` payload model is unmet too (the app could not execute it),
  with the validation error as the reason. A manifest tool issues as-is (arg shape is the app's
  concern). A valid command becomes `CommandDraft(target, type, args, confidence=<model's>,
  calibrated=False, rationale=reason, expires_at=<model's or None>, about=about)`; the facade
  calibrates (`FixedCalibrator`, rule 8), fills missing deadlines (`ExpiryPolicy`) and withholds
  commands already past their deadline (`Gate.expired`, rule 9).
- `dispatch` → `DispatchRequest(title=goal[:60], goal, completion_criteria=(), context=(ContextItem("context", context),),
  tool_scope=tools, deadline, budget=Budget(max_wall_seconds=min(seconds until deadline, mission_seconds)), sources=about)`
  (§12 deviation 8: the prompts doc's `deadline` is the budget's source).
- `about` binding is the item-grain provenance: the decision basis cites each `about` entry as
  `BasisRef("memory", entry_id)`; the command's work record carries `about`.
- `relied_on` = the state keys of every `about` entry (commands, dispatch, plan ops), every entry id
  that appears verbatim in `review`, and every `surface/work/*` record rendered in `OPEN_WORK`.
- Rule 2 fallback: a wake whose `woke_by.kinds` include `user_request` that yields no `ui.*`
  command to the requesting app gets a core `ui.notify` acknowledgement draft (validated and
  calibrated like any command).
- `exit_check.py`: the prompts doc §6 ask; `ExitVerdict(verdict, until, reason)`. A permanent
  failure of the ask is contained by the facade (§9.1): recorded, and the entry re-checked later.
- Cost: every ask's usage is summed into `cost`; the facade records it as
  `BasisRef("cost", "calls=<n> in=<tokens> out=<tokens> usd=<x>")`.

### 8.1 Plans (M8, `plans.py`)

```python
class Step(BaseModel):  step_id: str; kind: Literal["effect","review"]; at: datetime|None=None; every: str|None=None (ISO 8601 duration); from_: datetime|None (alias "from"); until: datetime|None=None; command: StepCommand|None=None; question: str|None=None
class Plan(BaseModel):  plan_id: str; version: int; about: tuple[str,...]; ends: datetime|None; steps: tuple[Step,...]; status: Literal["active","stopped","ended"]; installed_by: str; installed_at: datetime; updated_at: datetime
def parse_duration(text) -> timedelta           # PnDTnHnMnS subset
def next_occurrence(step, *, after: datetime) -> datetime | None
def install(plan, *, now) -> tuple[Delta,...]   # surface/plans/<id> + one pending timer per step's first occurrence (+ plan_end when `ends` is set)
def amend(plan, op, *, now, pending: Sequence[StateRecord]) -> tuple[Delta,...]   # version+1, steps replaced, the old version's pending timers marked "discarded", new timers
def stop(plan, *, now, pending) -> tuple[Delta,...]      # status stopped, pending timers discarded
def fire(plan, step, at, *, now) -> Fired        # the effect command (pre-approved) or the review question, plus the next occurrence's timer delta and the fired record's completion
```

- Effect steps are **validated at install and amend** with the same per-command check as §8: a
  step whose `(target, type)` no registered app can execute is dropped from the installed version
  with a `BasisRef("unmet", ...)`; an op left with no valid step is dropped with the reason. A plan
  therefore never issues to a target that cannot answer (rules 9 and 10).
- Timer records use the Runtime's existing shape (`scheduler/timers/<id>`: `timer_id`, `due_at`,
  `status`, `payload`); ids `plan:<plan_id>:<step_id>:<occurrence>`; payload
  `{"kind": "plan_step", "plan_id", "plan_version", "step_id", "at"}`, `{"kind": "plan_end", "plan_id", "plan_version"}`,
  `{"kind": "until", "entry_id"}` (§7), `{"kind": "import_idle", "import_id"}` (§9.1),
  `{"kind": "command_expiry", "command_id"}` (§9.2). A fired timer whose `plan_version` is not the
  plan's current version, or whose plan is not `active`, is stale: its record is marked `discarded`
  and nothing issues (rule 10).

## 9. The facade and the seams (M11, plus small additive changes landed early)

### 9.1 `core/v0.py` — `EpistemicCoreV0`

Duck-types `EpistemicCore` (the `Core` Protocol in `core/core.py`): `ingest`, `hold_inbound`,
`release_inbound`, `held_inbound`, `register_manifest`, `register_plugin`, `handle`,
`record_failure`, `dispatch_status`, plus `import_open(space) -> bool` (read by the v0 router).
Commits only through the `Committer`.

Constructor: `EpistemicCoreV0(committer, state, ledger: EventLedgerReader, ingestor, commander, registry, *, calibrator, expiry, clock, ids, horizon=None, trim_threshold=64_000, import_idle=timedelta(minutes=10))`.

**Rules every handler follows** (they are what makes lane retries, restarts and two workers safe):

1. **One `handle`, one commit** — `handle` commits exactly once, through `Committer.apply`, and
   returns that commit's `Handled` (`applied.commands` aligned with `decision.commands`). The two
   documented exceptions are resumable: batch intake (one commit per chunk, progress in
   `imports/<id>`, so a retry resumes) and the post-commit trim (its own decision, see 6). Nothing
   may raise after the first commit of a `handle`: post-commit steps catch transient errors and
   defer them (the next commit re-triggers them).
2. **Deterministic ids for anything a retry could repeat**: `committer.emit(..., message_id=...)`
   derives the id from `(trigger ref, type[, index])` like `command_id`, so a retried emit is a
   ledger duplicate, not a second event.
3. **Every fired timer completes its record**: the handler of a `TimerTrigger` rewrites the fired
   record (`payload["timer_key"]`, guarded by `payload["timer_version"]`) with `status: completed`
   (or `discarded` when stale/closed) in its commit, as `pipeline/timers.py` does today, so the
   scheduler never re-arms it. Such a decision is `UPDATE_STATE` even when nothing else changed.
4. **Optimistic commits**: every `apply` passes `expected_version` = the version the handler read.
   On `StaleDecision` a handler without a model call re-reads and retries (8 attempts, as
   `EpistemicCore.handle`); the Ingestor re-applies its cached verb applications on the fresh
   entries (`ingestor.reapply`, no new model call, 3 attempts); the Commander re-reads its
   `relied_on` keys: unchanged → retry the commit at the new version; changed → rerun the ask (3
   attempts). `ingest_lock` (per space) still serialises Ingestor runs so each jurisdiction sees
   the previous commit; `command_lock` serialises wakes; lock order is ingest → command and no
   handler holds `ingest_lock` across a Commander call.
5. **Wakes are state**: a wake is due while `surface/wake/*` records exist (§7). A
   `SurfaceChangedTrigger` arriving while a wake runs returns NOOP ("a wake is running"); after its
   commit the running wake re-lists `surface/wake/*` (inside `command_lock`) and loops while any
   remain. A decision that leaves wake records pending lists their keys in its deltas, so the
   Runtime queues the trigger; `start()` queues one for every marked space with wake records.
6. **Size after every entry commit**: after any commit that touched `surface/entries/*`
   (per-chunk commits included) the facade measures the rendered surfaces; above the threshold it
   emits `ppma.surface_oversize` and runs one `ingestor.trim` (own decision; at most one running
   per space; the next commit re-checks). When a trim ran, `handle` returns the trim's `Handled`,
   whose deltas re-list any pending wake records.
7. **`about_me` changes are announced**: after a commit with `external_changed`, the facade emits
   `ppma.memory_updated` `{view: "about_me", version: <space version>}` (deterministic id).
8. **Space marker first**: `committer.mark_space(space)` before a space's first `apply`
   (idempotent).
9. **Rule 11**: a permanent model failure in any stage is contained in the handler that asked:
   recorded (`record_failure`: NOOP decision + `ppma.trigger_failed`), the fired timer completed or
   re-armed, and `handle` returns normally. Only `TransientInferenceError` propagates, before the
   first commit.
10. **Stale timers do nothing**: a `TimerTrigger` whose `timer_key` record is gone or no longer
    at `timer_version` was superseded by a later commit (a re-planned step, a re-armed check, an
    expiry already settled); the handler commits a NOOP that says so and executes no effect.
11. **Every NOOP is committed**: "no wake is due", "a wake is running", a stale timer, an unknown
    timer kind, an import already closed are decisions under `decisions/` like any other, so the
    id the Runtime and the activity board carry always answers `explain` (invariant 9).
12. **Expiry timers carry the grace**: `scheduler/timers/expiry:<command_id>` is due at
    `expires_at + ExpiryPolicy.grace` (60 s, the Runtime's value), so app silence is called only
    after the window ADR-0011 grants an outcome; plan-effect commands get the same timer.
13. **Relied-on versions are read before the ask**: the wake snapshots every `surface/` record's
    version, then asks; a key the Commander relied on that moved during the ask (or appeared)
    fails the commit-time check and reruns the ask.
14. **A plan effect is rechecked when it fires**: `tools.check_command` against the current
    manifests; a tool the app no longer declares is an unmet capability on the record, not a
    command. Plan and step ids are key-safe (`[A-Za-z0-9_.-]{1,64}`): timer keys join them with
    `:`, so an id carrying one is refused at `validate_op`.
15. **A user request surfaces even when a stage fails for good** (spec §14 rule 2): the
    Ingestor runs the deterministic fallback alone, with the failed stage in the decision's basis.
16. **The v0 router follows a batch's session markers**: the doorbell routes a whole batch before
    recording any of it, so the router treats an `import.started` it routed as open and the
    matching `import.finished` as closed until the Core's recorded state (`open_import_id`) has
    caught up; a finish for another id changes nothing. A failed trim returns the intake's own
    decision, so the wake it left still reaches the Runtime.

`handle(trigger, profile)`:

| Trigger | Does |
|---|---|
| `EventTrigger` `import.started` | writes `imports/<import_id>` = `{status: open, source, expected, started_seq, started_app, chunks: [], chunks_done: 0, failures: []}` + an `import_idle` timer (due now + `import_idle`); `UPDATE_STATE` |
| `EventTrigger` import member | never reaches `handle`: the v0 router routes members to no lane (record only, §9.2) |
| `EventTrigger` `import.finished` / `TimerTrigger import_idle` | `import_idle`: if the newest member was recorded less than `import_idle` ago, re-arm (complete this record, write the next) and stop; else close. Closing: members = the space's ledger entries with `started_seq < seq < close seq` that are app events (not `user.*`, `command.outcome`, `import.*`, `ppma.*`), plus any with `correlation_id == import_id`; chunk them once (§7), store `chunks`, then one `apply` per chunk (UPDATE_STATE; `chunks_done`), `ppma.import_progress` after each (targeted at `started_app`) and the post-entry hooks of rule 6–7 (the `about_me` announcement, the size check and trim) after each chunk, `ppma.import_finished` at the end; the last commit writes `imports/<id>` closed, discards the idle timer, and `surface/wake/<decision_id>` with kind `batch_finished`. If the trigger's retries are exhausted, `record_failure` also closes the import as `failed` and emits `ppma.import_finished` with `failures`, so no event is ever held by a dead session |
| `EventTrigger` `command.outcome` | under `ingest_lock`: label delta (as today), `surface/work/<command_id>` → `answered` with the outcome's `result`/`status`, `scheduler/timers/expiry:<command_id>` discarded; then `ingestor.ingest(skip_gate=True)`; the wake record carries kind `answer`; one commit |
| other `EventTrigger` | under `ingest_lock`: `ingestor.ingest(skip_gate=<rule 1>)`; one commit (`apply`); then rule 6 |
| `UserMessageTrigger` | `converse.reply` ask (prompts doc §10) over the external surface and open work; NOOP with `reply` |
| `TimerTrigger command_expiry` | label `no_outcome` (as today), `surface/work/<id>` `silent` (#377; was settled), timer completed; wake record kind `outcome` |
| `TimerTrigger plan_step` | under `command_lock`: stale → `discarded`; effect → calibrated command commit (+ work record, next occurrence's timer, this record completed); review → `commander.wake` with kind `plan_step` and the step's question (same commit as the record's completion) |
| `TimerTrigger plan_end` | plan `ended`, pending timers of that version discarded, record completed |
| `TimerTrigger until` | under `ingest_lock`: stale (entry retired or `until` moved later) → `discarded`; else `commander.exit_check`: `keep` → `ingestor.keep` (new `until`, new timer); `let_go` → `ingestor.let_go`; `act` → `ingestor.keep` with `until` + 24 h and a wake record of kind `until`; the record is completed in the same commit. A failed check is recorded and the entry re-checked 24 h later |
| `SurfaceChangedTrigger` | if `command_lock` is held → a committed NOOP (rule 11); else under it: read `surface/wake/*`; none → a committed NOOP without a model call; else `commander.wake(woke_by)` and commit (rule 4) with calibrated confidences, the work records (`surface/work/<command_id>` for each issued command, `surface/work/<dispatch_id>` for a dispatch), plan deltas, `scheduler/timers/expiry:<command_id>` per issued command, and the deletion of the wake records read; then loop (rule 5) |
| `DispatchResultTrigger` | one commit: `dispatches/<id>` → completed/failed (as the legacy `_handle_dispatch_result` does), `surface/work/<dispatch_id>` answered with the report and proposals, the Ingestor's deltas for the report (`ingestor.ingest` over a synthetic `ppma.mission_reported` message, skip gate), a wake record of kind `mission_report`; the `ppma.mission_reported` event itself is emitted with a deterministic id after the commit |

Decision records carry the usual fields plus `basis` entries of kinds `event`, `memory` (entry
ids), `plugin` (version refs), `unmet`, `cost`, `size`, `timer`, `dispatch`.

### 9.2 Seams in existing modules (additive; legacy behaviour unchanged)

- `core/core.py`: `class Core(Protocol)` (landed, 9d5f2e0) gains `import_open(space) -> bool`
  (legacy returns `False`). `EpistemicCore.register_plugin` raises `NotImplementedError`.
- `core/triggers.py`: `SURFACE_TRIGGER_PREFIXES` (landed) gains `"surface/wake/"`.
- `core/commit.py` (landed: public `command_id`, `emit`, `commit_system`, `mark_space`, `about` on
  commands): `emit` gains `message_id: str | None = None` (a duplicate id returns the existing
  entry).
- `runtime/ingress/router.py`: the legacy `Router` routes `import.*` to no lane (record only), so
  the fixture take never runs intake on an import session; a new `V0Router(core)` for `--core v0`:
  `user.*` → interactive; `command.outcome`, `import.*`, `ppma.*`-less standard types → background;
  an app event while `core.import_open(space)` → no lane; everything else → background (no
  `decide` call: the gate is in the Ingestor).
- `runtime/service.py`: `start()` also refreshes the scheduler for every space under `spaces/`
  (landed) and queues a `SurfaceChangedTrigger` for a marked space that has `surface/wake/*`
  records; `_schedule_command_expiries` skips a command whose decision committed
  `scheduler/timers/expiry:<command_id>` (v0 keeps expiries as committed timers, so they survive a
  restart); `Runtime(inbound_max_hold=...)` is passed to the sequencer.
- `core/decisions.py`: `CommandDraft.about` (landed).
- `runtime/demo/tap.py`: `surface/entries/<id>` changes render as `memory` entries (`view:
  "about_me"`, `statement_id: <entry id>`, `op: added|updated|retired`, `text`, `confidence`,
  `origin`); `surface/plans/*` as `plan` entries; `surface/work/*` and `surface/wake/*` ignored.
- `core/views_v0.py`: `ViewsV0(Views)`: `memory_views` lists `about_me` when the space has any
  entry; `memory_view("about_me")` renders the external surface (statement id = entry id, text =
  claim text, origin user→`user`, app→`app`, else `inferred`, confidence, `editable=False`,
  `updated_at` = `last_changed`, `version` = the space version); `explanation` via
  `skeleton.explain`.
- `bootstrap`: `_wire(..., core="legacy"|"v0", agent: Agent | None)`; v0 wires `V0Router(core)`,
  `Runtime(state=state)` (scheduler on in every profile), `harness=AskHarness(agent)`, `ViewsV0`,
  `intake_batch_size=1` (the facade ignores `EventTrigger.batch`; batching is the import's job).
  The demo profile's timing knobs follow **whether the agent is live** (not `--inference`): with a
  live agent `settle_timeout` = 1800 s, the lane retry = `LLM_LANE_RETRY`, `inbound_max_hold` =
  600 s. `build(profile, core=..., agent=..., agent_model=..., plugins=...)`; `cli.py`: `--core
  {legacy,v0}` (default legacy), `--agent {fake,claude-code,openai}` (default `fake`; `openai`
  uses the `PPMA_LLM_*` env), `--agent-model`, `--plugins <dir>`. `--inference record|replay` with
  v0 wraps the agent in `ReplayAgent`.

### 9.3 Record shapes shared by the Ingestor, the Commander and the facade

All in the user space; every datetime is ISO 8601 UTC text.

| Key | Value |
|---|---|
| `surface/entries/<entry_id>` | `Entry.model_dump(mode="json")` (§4.1) |
| `surface/work/<id>` | `{"kind": "command" \| "dispatch", "id", "about": [entry ids], "target", "type" (command) \| "goal" (dispatch), "title", "issued_at", "status": "open" \| "answered" \| "silent" \| "settled", "answer": <outcome payload / mission report> \| null, "answered_at": ... \| null, "decision_id", "expires_at": ... \| null}`. Rendered into `OPEN_WORK` and each entry's `open_work` (`render.OpenWorkItem`) while `status != "settled"`; `silent` = the deadline passed with no outcome; a Commander decision settles the finished records it saw (#377) |
| `surface/plans/<plan_id>` | `Plan.model_dump(mode="json")` (§8.1); active plans render into `OPEN_WORK` as `kind: "plan"` |
| `surface/wake/<decision_id>` | `WakeNote.model_dump(mode="json")` (§7): `{"kinds": [...], "refs": [...], "at"}` |
| `imports/<import_id>` | `{"status": "open" \| "closed" \| "failed", "source", "expected", "started_seq", "started_app", "started_at", "closed_at", "chunks": [[message ids], ...], "chunks_done": n, "events": n, "entries_created": n, "failures": [str]}` |
| `scheduler/timers/<id>` | `{"timer_id", "due_at", "status": "pending" \| "completed" \| "discarded" \| "failed", "payload": {...}}` with the payload kinds of §8.1 |
| `decisions/<id>`, `commands/<id>`, `dispatches/<id>`, `calibration/labels/<id>` | as today (`core/records.py`, `core/commit.py`) |

The Core's asks go through `core/asking.py` (`Asks.json`, `Asks.text`, `Cost`, `now_block`,
`json_block`, `text_block`, `instructions`): one module owns the preamble and the cost accounting.

## 10. Missions (M9) — `hyper_agent/adapters/harnesses/ask.py`

`AskHarness(agent: Agent, *, clock)` implements `Harness`: `run(envelope)` → one `ask` with
`task="mission.run"`, context = goal, context items, deadline; `tools` = the envelope's
`tool_scope` rendered as `ToolSpec`s (from the manifests the facade put into the context);
`budget` from the envelope; answer shape = prompts doc §8. Returns `DispatchResult(outcome, report,
evidence, artifacts=(), log, proposed_delta={"commands": [...], "plan": {...}})`. A shape failure or
error → `FAILED` with the reason in `log`, never an exception (the worker also guards). The
`authorized_scope` rule language is not used. The `Harness` port and `DispatchEnvelope` stay as
the Runtime ↔ Missions seam (§12 deviation 9).

## 11. Verification (spec §17)

- Unit tests per module (every primitive rule, verbs, categories, render/size, chunking, plans,
  plug-in validation, skeleton/explain, each adapter with an injected runner/transport).
- `tests/api/test_v0_system.py`: the real API on `--core v0` with a scripted `FakeAgent`
  (`bootstrap.build("fake", core="v0", agent=FakeAgent(script))`): events → entries on the right
  surface and a `ppma.memory_updated` on `/stream`; the Commander issues commands that reach
  `/stream`; a plan installs, its effect step fires on the scheduler and its outcome returns; a
  dispatch runs through `AskHarness` and its report comes back; `explain` reads well; an import
  session runs batch intake, resumes after a transient failure at chunk 2 of 3 with one evidence
  replica per source event, and emits `ppma.import_finished`.
- `tests/api/test_v0_rules.py`: one test per §14 rule whose fake answer tries to break it (rule
  11: malformed answers, a timeout, an unknown tool beside a valid one, a failed mission, an
  oversize surface, a failed exit check).
- `tests/live/test_v0_live.py` (`@pytest.mark.live`): the same system flows on `ClaudeCodeAgent`;
  prints calls, tokens and wall time per test.
- `--core legacy`: `make check` and `make scenarios` unchanged.

## 12. Deviations from the spec (so far) and why

1. **Extract records carry `asserted`** (prompts doc §2 shape gains one boolean with guidance).
   The spec says `origin: app` is "what an app reported about itself", derived from the event's
   real source, never claimed by the model. The Core cannot tell mechanically whether a record is
   the app's own record (a logged meal, a goal it holds) or content the app carries (a mail body,
   a document), so extract says which; the Core still derives the origin from the event's source
   and only ever grants `app` to a record of that app's own event. A `user.*` event is `user`
   whatever the flag.
2. **USER entries are protected like APP entries** (§7.1 names only `app`): only the user changes
   what the user stated; the model may contradict or supersede with a new entry. **The Core actor
   may retire any situation and move its `until`** (let go, keep, trim): retiring attention is not
   changing the app's record (spec §9).
3. **The mission report enters the Ingestor as a PPMA-internal ledger event**
   (`ppma.mission_reported`, appended by the Committer), not through the HTTP doorbell, which
   rejects PPMA-sourced messages by contract. Same path through the Ingestor and the Commander.
4. **Surface size is estimated** as `ceil(chars / 4)` tokens; the threshold stays 64k "tokens".
5. **Plug-in registration surface**: `--plugins <dir>` at startup and the demo-only
   `PUT /_demo/plugins/{kind}/{name}`; the bridge path comes later (#137).
6. **Coalescing and the relied-on check** use state: wake records (`surface/wake/*`) consumed by
   the Commander's commit, and an optimistic commit at the version observed after re-reading the
   relied-on keys; a stale commit reruns the model only when a relied-on key changed (§15).
7. **Import membership is a ledger range, not only a `correlation_id`**: the demo apps load
   history through `/_sim/load` and stay unchanged (spec §6.6), so their historical events carry
   no `correlation_id`. A member is an app event recorded between `import.started` and the
   session's close (or one carrying the `import_id`); `user.*` and `command.outcome` keep the
   per-event path meanwhile. The sender in the demo is the `megaentrance` app (the PPMA app, one of
   the two import paths the spec names) behind a `/_sim/import` poke, because the suite's director
   never posts in an app's name (suite AGENTS.md invariant 6); the director flushes the apps and
   drains PPMA before `import.finished`, and the idle timer is only the safety net.
8. **A dispatch's budget derives from its `deadline`** (the prompts doc replaced the spec's
   `budget` field): `max_wall_seconds = min(seconds until deadline, mission_seconds)`.
9. **The `Harness` port and `DispatchEnvelope` stay** as the Runtime ↔ Missions seam; v0
   implements them over `ask` (`AskHarness`). The six model ports are unused by v0 code and go
   with the legacy pipeline (#278).
10. **Per-category extract calls are not in v0** (`Category.own_call` is not implemented); a
    multi-modal event routes by its attachments' media class instead (plan §3).
11. **`converse.reply`** is a tenth prompt (prompts doc §10): the west door of ADR-0020 is not
    built, so the API's `/converse` keeps answering, from the external surface.
12. **Command expiries are committed timers under v0** (`scheduler/timers/expiry:<id>`), so a
    restart cannot leave open work pending forever; the legacy in-memory `ExpiryTimers` path stays
    for `--core legacy`.
13. **v0 is a second Core, not a second path inside the legacy one.** AGENTS.md §7 names
    `Deliberation.run` as the single reasoning entry point; v0 does not call it. The rule guards
    against two reasoning paths in one Core, and v0 keeps that guarantee for itself: every model
    question goes through `ask`, every trigger through `EpistemicCoreV0.handle`, every change
    through the `Committer`. `--core` selects one Core per process (plan §9.2); the two never run
    together, and the legacy pipeline retires with the main swap (#278), when AGENTS.md §7 names
    `handle` instead. Until then the rule reads per Core.
14. **The Core has a `start`.** The Runtime calls `Core.start()` before it routes anything, on
    every generation: the v0 facade rebuilds the import-session flag the router reads from
    `imports/*` records of every marked space, and registers the configured plug-in seeds
    (`--plugins`, the suite guide) in that generation's store, skipping a seed whose stored body is
    unchanged. The legacy Core's `start` is a no-op.

## 13. Milestone order and parallelism

| Wave | Milestones | Depends on |
|---|---|---|
| 1 | M1 (`ask`), M2 (surface), M6a (`import.*` contract) | this plan |
| 2 | M3 (plug-ins), M4 (skeleton, explain), M1b (media), seams §9.2 | M2 |
| 3 | M5 + M6b + M10 (Ingestor, batch, trim), M7 + M8 (Commander, plans) | waves 1–2 |
| 4 | M9 (missions), M11 (facade, bootstrap, CLI, views, tap, demo routes), system and rule tests | wave 3 |
| 5 | review, docs (spec deviations, ARCHITECTURE.md, AGENTS.md §2, contract.md), live tests, PR | wave 4 |
