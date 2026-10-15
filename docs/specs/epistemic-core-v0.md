# Epistemic Core v0

- Status: **Draft** (PPMA#256). The owner's decisions come from the discussion recorded on #256
  (Alignments 1–3, 2026-10-15) and the review of this spec's first draft (2026-10-16). §19 lists
  what is still open.
- On acceptance, ADRs follow from this spec (§18). Until then the accepted ADRs stay in force for
  the code on `main`.

## 1. Why v0

The real-model rehearsals (3–16, `route-a/real-model`) showed three problems:

- **Representation, not reasoning.** Almost every failure was the model not *seeing* the right
  state: this week's meals, the goals, the manifests, the answers to PPMA's own queries, which hub
  a command belonged to. Every question gets one flat pile of stored records (replicas included),
  rationed by a priority list under a character budget. The fixes kept re-ranking that pile.
- **Cost.** The Core calls the model where nothing epistemic happens: decay crossings, PPMA's own
  query answers, re-deriving the same plan six times (#225, #254).
- **Route B has nothing to plug into.** The model writes memory operations and whole action
  plans, and the Core only gates them. A swap of engines should change models, not the Core.

v0 rebuilds the Core around one idea: **the surface is everything a model ever sees, and every
model call goes through one small boundary.** Route A and Route B run the same Core; only the
agents behind the boundary differ.

**Guiding principle.** A rough design is good enough. Give the model room to produce valuable
results; do not add rigid fixes that limit what it can do. The Core keeps only the few rules that
must hold whatever the model says (§14).

## 2. Vocabulary

| Term | Meaning |
|---|---|
| **entry** | One thing PPMA holds: user input, an app's report, something extracted or inferred. Replaces "memory item" and "face" |
| **surface** | The rendered set of entries a model or an outsider sees. Two of them: **external** and **internal** (§5) |
| **profile** | Long-term entries: preferences, patterns, relations, goals, procedures, concepts. Always on a surface |
| **situation** | Short-term entries: episodes, commitments, current facts, and situations PPMA derives ("this week is drifting from the weight goal"). Each carries an `until` |
| **`until`** | When a situation is expected to leave the surfaces. When it passes, the model decides: keep, act or let go (§9). There is no decay curve |
| **evidence** | What supports an entry (replicas). Inside the Core only; never on a surface |
| **Ingestor** | The Core module that turns events into surface changes: gate → extract → jurisdiction → commit |
| **batch intake** | The Ingestor's path for a large batch of events, e.g. history import (§6.5): no gate, chunked |
| **Commander** | The Core module that decides commands, asks, dispatches or silence, and runs plans |
| **plan** | Scheduled steps the Commander installed (e.g. a 3-day monitoring plan). Pre-approved steps run without a model call |
| **dispatch** | The act of handing work to Missions (the action term); **mission** is the component term |
| **skeleton** | The permanent record of what PPMA did and why: event, entry, decision, command and outcome nodes with typed links and one-line summaries |
| **`ask`** | The one call shape between the Core and every agent or model (§13) |
| **plug-in** | Text and small data stored as state records: app usage instructions, categories, verbs, the suite guide (§12) |

## 3. The shape

```
apps ──events──► Runtime doorbell ──► Ingestor ─────────────────────────────┐
                                        1 gate         (sees both surfaces) │
                                        2 extract      (sees the event only)│ commit
                                        3 jurisdiction (sees both surfaces) │
                                                                            ▼
                                                              entries + skeleton
                                                                            │ surface changed,
                                                                            │ plan step due,
                                                                            │ an entry's until passed
                                                                            ▼
                         Runtime delivery ◄── commands ◄── Commander (sees the external surface)
                         Missions ◄────────── dispatches ◄─┘
apps ──outcomes, answers──► doorbell (back into the Ingestor)
missions ──reports────────► doorbell (back into the Ingestor)
```

- The Ingestor and the Commander are **two modules of the Epistemic Core that run asynchronously**,
  like two spinning wheels. The Ingestor's three stages are sequential for one event. The Commander
  is not a fourth stage: it wakes on its own triggers (§8.1) and issues non-blocking acts.
- Both commit only through `core.commit` (invariant 3). Missions never commit (invariant 4).
- Everything PPMA does comes back as an event: command outcomes, answers to asks, mission reports.

## 4. The entry

```
entry_id        ULID
category        a built-in or plug-in category, namespaced for plug-ins (`<app>.<name>`)
claim           text (one line, readable) + data (structured, per the category)
origin          user | app | extracted | inferred
confidence      0..1, set by the model; 1 for what the user or an app actually stated
tier            profile | situation (category default; the model may override with a reason)
until           situation only: when it is expected to leave the surfaces (set by the model)
links[]         typed: evidence_for, derived_from, about, contradicts, part_of
open_work       commands and plans that hang on this entry (situations only)
lifecycle       active | retired (with the replacing entry, if any)
times           first seen, last seen, last changed
evidence        replicas: event id, when, a one-line summary   ← never rendered on a surface
```

- **Confidence is set by the model.** The model sees the evidence count and the times as
  metadata when it judges. The only fixed values: what the user said and what an app reported
  about itself are confidence 1. There is no Beta posterior and no promotion threshold.
- **No interest score.** How interesting an entry is, the model judges from content and times.
  The only mechanism is `until` (§9).
- **No pins in v0.** The user does not edit memory directly. A `user.correction` is user input
  at confidence 1, and the model weighs it like any input. A later "review and edit the surfaces"
  feature (a permanent user-typed section) is a thin layer over the user-input / PPMA-inferred
  split the UIs already show. Invariant 11 (the apps' execution-policy entries) is unchanged.
- **Abnormal things surface.** Jurisdiction's task explicitly asks what in the input deviates from
  what PPMA holds (goals, patterns, preferences). An over-target meal becomes a situation entry
  because it is abnormal, not because meals are tracked.

## 5. Surfaces

- **External surface:** active entries with confidence ≥ the threshold (default 0.5, a category
  plug-in may override). It is what the Commander acts on and the only thing outsiders see:
  missions, chat agents (ADR-0020), memory views.
- **Internal surface:** active entries below the threshold. PPMA holds them as hypotheses. The
  gate and jurisdiction see them, so evidence for a weak entry is not thrown away as noise.
- The split is a **derived view**, not stored state. An entry moves between them when its
  confidence crosses the threshold; nothing else happens.
- Every active entry is on a surface. A situation leaves when its `until` passes and the model
  lets it go (§9), or when it is retired.
- **Rendering.** Each entry renders as: id, category, claim text, the key data fields, origin,
  confidence, tier, `until`, links (ids), open work, evidence count, times. Never the replicas.
  No ordering is required: the surface is the full context every decision is based on.
- **No budget.** The surface is kept small by design (no replicas, entries leave when they stop
  mattering), never by a hard cap on what a call may see. Size has a trigger instead (§10).
- **Memory views.** `about_me` becomes a rendering of the external surface. The wire statement
  shape is unchanged (§16).

## 6. The Ingestor

One event at a time per space, in ledger order. Gate calls may run ahead in parallel; jurisdiction
is sequential, so each decision sees the surface the previous one committed.

### 6.1 Gate

- **In:** the event (with attachments, §13.3) and both surfaces.
- **Asks:** is this noise, or worth digesting? If worth digesting, which categories does it touch?
- **Answer shape:** `{"verdict": "noise" | "digest", "categories": [...], "reason": "..."}`.
- **Fixed rules:** `user.*` events, answers to PPMA's asks, outcomes of PPMA's commands and
  mission reports are never noise.
- **Noise:** recorded in the skeleton with its summary; the raw payload has no pointer (§11).
- Route A: an LLM. Route B: a System-1 model with a closed-options answer.

### 6.2 Extract

- **In:** the event (with attachments) and the descriptions of the categories the gate picked.
  **No surface.**
- **Asks:** extract records for each category; report any other categories present.
- **Answer shape:** `{"records": [{"category", "text", "data"}], "other_categories": [...]}`.
- Extract never resolves identity (which Alex, "the usual run"). Jurisdiction does that.
- **One call by default.** A category plug-in may ask for its own call (e.g. a different agent).
  A non-empty `other_categories` triggers one second pass with those descriptions.

### 6.3 Jurisdiction

- **In:** the extracted records, both surfaces, and the descriptions of the registered verbs.
- **Asks:** what does each record do to memory? Also: what in this deviates from what PPMA holds?
- **Answer shape:** a list of verb applications, each `{"verb", "args", "reason"}` (verbs: §7.2).
- The model chooses confidence, tier (override), `until` and links.
- The Core validates each verb against the primitives (§7.1) and applies the valid ones. An
  invalid verb application is dropped with its reason in the decision; the rest still apply.

### 6.4 Commit

One atomic commit per event through `core.commit`: entry changes, evidence, skeleton nodes and
links, and the list of surface changes this commit made. Provenance is recorded (invariant 9).

### 6.5 Batch intake (history import)

A large batch of events, such as the history a user brings in, takes its own path through the
Ingestor:

- **No gate.** Every event in the batch is processed.
- **Chunking.** Events are sorted by `occurred_at` and packed into chunks under a size target
  (default 60k characters of rendered events). **An event is never cut**: one that exceeds the
  target alone forms its own chunk. A chunk boundary prefers a change of day, so events of one
  day stay together when they fit.
- **Per chunk:** one extract call over the chunk (all categories), then one jurisdiction call
  with the chunk's records and both surfaces as they stand after the previous chunk, then one
  commit. Patterns across the whole history can form because each chunk sees what the earlier
  chunks committed.
- **No Commander wakes during the batch.** When the batch ends, the Commander wakes once, with
  "batch intake finished" and the surface as it stands.
- **Opening a batch:** a batch intake session is opened and closed explicitly. In the demo, a
  `/_demo` request around the history beat; for real use, a connector's first sync (the bridge,
  #137). Events that arrive while a session is open belong to it. The dedicated import module
  (#251) grows from this path.

## 7. Kernel primitives and verbs

### 7.1 Primitives (fixed, in the Core)

`create_entry`, `set_claim`, `set_confidence`, `set_tier`, `set_until`, `add_evidence`,
`add_link`, `remove_link`, `retire`.

The primitives enforce the only memory rules:
- An entry stated by an app about its own record (`origin: app`) can be changed only by that app
  or by the user.
- `origin` is derived from the event's real source, never from the model's answer: a model cannot
  claim user or app authority (as today, PPMA#139).
- Ids must exist; a retired entry cannot be changed, only replaced by a new one.

### 7.2 Verbs (plug-ins)

A verb is data: a name, a description the model reads, preconditions, and its effect as a list of
primitives with arguments filled from the model's `args`. A verb that needs logic beyond composing
primitives is code and needs a release.

The **built-in set is today's nine verbs** (ADR-0016 §4, `core/memory/operations.py`), restated
for v0:

| Verb | Meaning for the model | Primitives |
|---|---|---|
| `observe` | Admit a new entry | `create_entry`, `add_evidence` |
| `reinforce` | This is more evidence for entry X | `add_evidence`, optionally `set_confidence` |
| `replace` | X's value changed (a situation's current value) | `set_claim`, `add_evidence` |
| `supersede` | X is replaced by a new entry; X stays in history (profile changes) | `create_entry`, `retire` X, `add_link` |
| `contradict` | This conflicts with X; keep both and link them | `create_entry`, `add_link` (contradicts) |
| `promote` | X is now trusted (raise confidence, e.g. into the external surface) | `set_confidence`, optionally `set_tier` |
| `link` | X and Y are related | `add_link` |
| `resolve` | X is settled or done | `retire` |
| `deactivate` | X no longer matters | `retire` |

Suites may add verbs (§12).

### 7.3 Categories

The **built-in set is today's ten categories** (ADR-0017 §3a, `core/memory/categories.py`):
`fact`, `goal`, `preference`, `pattern`, `relation`, `commitment`, `episode`, `decision`,
`procedure`, `concept`. Each gains a description for the model, written from ADR-0017's table
(its examples and admission boundaries, e.g. "a `pattern` is observed regularity; a `preference`
asserts a desire"). The identity fields stay as a hint for jurisdiction, not as a deterministic
merge rule. Promotion, TTL, salience and pin policies go. The default tier: `goal`, `preference`,
`pattern`, `relation`, `procedure`, `concept` are profile; `episode`, `commitment`, `decision` are
situations; `fact` is decided per entry.

## 8. The Commander

### 8.1 What wakes it

| Trigger | Example |
|---|---|
| An external surface change | a situation entry created, updated or retired; an entry crossing into the external surface |
| An answer or outcome tied to open work | a query answer, an answered ask, a mission report |
| A plan step falling due | "review the readings every 12 h"; "set monitoring back to normal on Tue 10:00" |
| An entry's `until` passing | the exit check (§9) |
| Batch intake finished | §6.5 |

### 8.2 The call

- **In:** the external surface, what woke it, the tools (manifests, app usage instructions,
  standard `ui.*` commands), the suite guide (plug-in text).
- **One `ask`**, with sections: a short review, then a typed plan:
  ```
  {"review": "...",
   "commands": [{"target", "type", "args", "about": [entry ids], "confidence", "reason", "expires_at"}],
   "dispatch": {"goal", "context", "tools", "budget", "about": [entry ids]} | null,
   "plans":   [{"op": "install"|"amend"|"stop", "plan_id", "about", "steps": [...], "ends"}],
   "silence": "reason, when nothing is done"}
  ```
- No separate scoring call and no second gate: if the model issues a command, it goes out.
- `about` binds each command, dispatch and plan to the entries it serves. Answers come back to
  those entries' open work, and the next wake continues the plan instead of re-deriving it (#254).

### 8.3 Tool choice

The model gets MCP-like context for every tool, with the app's usage instructions. There is no
cosine matching and no repair step. A command naming an unknown (target, type) is **recorded as
an unmet capability** and stays visible. It is never dropped silently, and it never drops the
other commands of the same decision (#248).

### 8.4 Confidence on commands

Each command carries the model's confidence. It passes through a **confidence step** before it
is emitted (invariant 10): on Route A it is replaced by the suite's declared prior per command
type (`FixedCalibrator`, ADR-0022 §4); on Route B a System-1 model answers it, calibrated on
outcomes (#52, #160). The apps' execution policy decides auto vs ask from it (ADR-0006).

### 8.5 Plans

A plan is versioned state attached to its entries' open work. Minimal step format:

```
{"step_id": "ecg-1",
 "kind": "effect" | "review",
 "at": "<time>"                                  one-shot
   | "every": "PT8H", "from": "<time>", "until": "<time>",   recurring
 "command": {"target", "type", "args"}           kind effect: pre-approved at install
 "question": "..."}                              kind review: what the Commander should look at
```

- **Runtime:** each due occurrence is a committed timer, so it survives a restart. A recurring
  step arms its next occurrence when one fires, until its `until`. An **effect** step issues its
  pre-approved command with no model call; the outcome comes back as an event like any command's.
  A **review** step wakes the Commander with the step's question.
- **Amend and stop:** an `amend` replaces the plan's steps and bumps its version; timers of an
  older version are discarded when they fire (as today's stale-timer rule). `stop` ends the plan
  and discards its pending steps. The Commander may amend or stop on any wake, e.g. on an outcome.
- A plan ends at its `ends`, on evidence, or when stopped.
- S2 in these terms: the abnormal heart rate becomes a situation → the Commander dispatches an
  investigation → the mission reports a warning and a 3-day plan (ECG 3×/day via the health app,
  only if the app declares that tool) → the Commander installs the plan → its steps run → the
  all-clear evidence retires the situation and the Commander stops the plan.

### 8.6 Dispatches

A dispatch is an `ask` with tools allowed and a larger budget. In v0 a mission is one-shot. Its
report returns through the doorbell as an event. Consent to send on the user's behalf is the
app's execution policy and the user's own answer (#111), not a scope language the model writes
(the `authorized_scope` rules of #244 go). Long-lived missions and injecting updates into a
running mission come later (#170, #279).

## 9. `until` and the exit check

- Jurisdiction sets a situation's `until` when it creates or changes it. New evidence may move it.
- When `until` passes, the Commander gets a short **exit check** with the entry and the surface:
  keep (a new `until`), act (a normal Commander pass), or let go (the entry leaves the surfaces).
  On Route A a cheap model call; on Route B System-1.
- Letting go retires attention, not truth: the entry is retired with the reason, and its raw
  evidence loses its pointer (§11).
- Profile entries have no `until`; they leave only when replaced or retired.

## 10. Surface size

- After each commit, the Core measures the rendered surface. When it exceeds the **trim
  threshold**, it records an internal event, `ppma.surface_oversize`.
- That event runs a **trimming pass**: a jurisdiction call whose question is "the surface is too
  large: merge, retire or summarise entries, and bring `until` forward where it fits". The
  trimming pass uses the same verbs and primitives, so it is recorded like any memory change.
  It runs in the Ingestor, not the Commander: only the Ingestor changes entries (ADR-0019 keeps
  action from changing memory).
- **Threshold:** configurable. Default **64k tokens**. 200k tokens (about 20% of a 1M window) is
  acceptable as an upper setting, but every gate, jurisdiction and Commander call carries the whole
  surface, so a high threshold multiplies the cost and latency of every call. The rehearsal
  surfaces measured 52–80k characters *with* replicas, roughly 13–20k tokens.
- One trimming pass at a time; if it does not bring the surface under the threshold, the next
  commit triggers another. Each trimming pass is recorded with the size before and after.

## 11. Skeleton and retention

- **Skeleton (kept for good):** a node per event, entry, decision, command, outcome, mission and
  plug-in version; typed links between them; a one-line readable summary on each node (kept for
  good, owner decision). It is what `explain` reads and what "Why?" renders (#255). Later, links
  gain weights from outcomes: the substrate for learning procedures and calibration (#52, #180)
  and the data for training a System-1 model (#160).
- **Raw payloads expire:** a raw event is kept while an entry on either surface points to it.
  PPMA does not assume an app keeps its own copy. **v0 tracks the pointers but deletes nothing**;
  collection is switched on once the summaries exist. Invariant 9 is reworded: provenance is
  always recorded; raw payloads may expire. Retention policy stays with #114.

## 12. Plug-ins

| Kind | Holds |
|---|---|
| App usage instructions | MCP-like "what this tool does, when to use it" |
| Category | name, description for the model, extraction hints, data fields, identity hint, default tier, surface threshold |
| Verb | name, description, preconditions, effect as primitives |
| Suite guide | playbook text, in every Commander prompt |
| Calibration priors | per command type (suite TOML at startup; not a state record) |

- **Plug-ins are state records**, like manifests: stored through `core.commit` with provenance,
  and read from state on every call. A new or changed plug-in takes effect on the next call that
  reads it. There is no reload step and nothing to recompile. Registering an app writes its
  plug-ins; in the demo the suite's setup registers them, and later the bridge does.
- **Extension only, never overwrite.** PPMA ships a minimal general set (the ten categories and
  nine verbs of §7). Suites add namespaced plug-ins that live in the suite repos, never in PPMA's
  repo, and cannot change PPMA's built-ins or another app's plug-ins. A plug-in may declare how
  its entries behave on the surface (e.g. "this category is profile"). This supersedes the scope
  rule in ADR-0013/0017.
- **Recorded:** each plug-in version is a skeleton node, so `explain` and replay know which rules
  shaped a decision.
- **Untrusted:** plug-in text enters prompts on the hot path. It is input to the model, never an
  instruction to the Core. The primitives (§7.1), the tool rule (§8.3) and flow policy (#137)
  bound what it can cause.
- The suite guide as learnable `procedure` entries is a later feature (#146).

## 13. The south boundary: `ask`

### 13.1 Shape

```
ask(request) → answer
  request: task, context (text + attachments), question,
           answer shape (free text | JSON schema | closed options), budget/deadline
  answer:  text or JSON, plus provenance (agent/model, time, cost if known)
```

- The Core depends on this one Protocol only. Every Ingestor stage, the Commander, the exit
  check, trimming and missions call it. It replaces `decide`, `extract`, `generate`, `perceive`,
  `embed` and `Harness`.
- A closed-options answer shape is the System-1 question; a System-1 adapter returns a
  probability per option, and the answer says whether it is calibrated.

### 13.2 Adapters

An OpenAI-compatible model; headless Claude Code CLI; Codex; local `opencode`; `opencode` on
hp-laptop; `fake` (tests, CI, invariant 12). Which agent answers which task is one table in
`bootstrap`. Record and replay wrap `ask`.

**For development, every task uses headless Claude Code on the development machine** (owner
decision, 2026-10-16). The other adapters follow.

### 13.3 Media

PPMA assumes no control over apps: an event may carry images or PDFs with no text. Detecting
text-only vs multi-modal is mechanical; the request carries the attachments, and the adapter
table routes it to an agent that can read them. One call with the media attached, not
VLM → text → LLM.

### 13.4 Kept out of the Core

Routing, retries and timeouts, media fetching, answer validation and repair, record/replay, cost
accounting: all behind `ask`. The Core never depends on prompt formats, CLI flags or model names.
This is what keeps the later HyperAgent layer (#162) a swap of `bootstrap` wiring, not a Core change.

## 14. Fixed Core rules

These hold whatever the model answers. They are the guarantee tests (§17).

1. `user.*` events, answers to asks, outcomes of PPMA's commands and mission reports are never noise.
2. A `user.request` reaches the external surface (at least its topic) and gets a user-facing answer.
3. An answered ask reaches a Commander wake (#250).
4. `origin` comes from the event's real source; a model cannot claim user or app authority.
5. An app's own record changes only by that app or the user.
6. Replicas never appear on a surface or reach an outsider.
7. Every decision, command, entry change and plug-in version is recorded with provenance.
8. No raw model confidence is emitted; the confidence step always runs.
9. A command past its deadline is never issued; an unknown tool is recorded, never silently dropped.
10. A plan's pre-approved steps run only while the plan is active.
11. **No model failure crashes PPMA.** A failed or malformed answer is contained in the stage that
    asked, recorded, and PPMA keeps running (§15).

## 15. Concurrency, ordering, failures

- The Commander reads a surface version. It commits unless an entry it relied on (its `about`
  and the entries its review cited) changed meanwhile. Any change to the surface is not enough to
  discard it. Otherwise it reruns on the newer version.
- One Commander wake at a time per space. Triggers arriving during a wake are coalesced into the
  next one.
- **An answer that breaks its schema is re-asked once**, with the validation error. If the second
  answer also fails, the failure is logged and recorded (`ppma.trigger_failed` plus a NOOP
  decision readable by `explain`), and processing continues with the next event, chunk or wake.
- **Transport failures** (timeouts, dropped connections) are retried by the lane with backoff, as
  today (#109, #200); once retries are exhausted they are recorded the same way.
- No failure inside one stage, event, chunk or wake may stop the lanes, the scheduler or the server.
- **Cost:** each decision records its calls and tokens in its basis (#225).

## 16. What changes outside the Core

- **North contract:** no breaking change. `about_me` statements render the external surface.
  "Why?" (`explain`) gains readable summaries from the skeleton (additive, #255).
  `user.correction` keeps its shape and becomes plain user input.
- **`/_demo/*`** (demo-only, outside the contract): the routes keep their current shapes, filled
  from v0. Situations fill the places hubs had, and fields with no v0 meaning stay empty. The
  "PPMA Live" panel (`tools/live-panel`) keeps working with no suite change. It is replaced later
  by an app interface for the Core.
- **Runtime:** the System-1 router's triage moves into the Ingestor's gate. The Runtime keeps the
  doorbell, lanes, the scheduler (now also running plan steps) and delivery.

## 17. Verification

v0 is verified by function, not by scenario beats. A model call can change the direction of a flow,
so a test checks that the system *works*, not that it follows a script:

- PPMA ingests events, processes them through each stage, and produces the expected kinds of
  results: entries on the right surface, commands, plans, dispatches, recorded decisions.
- Failures are handled cleanly: a malformed answer, a model timeout, an unknown tool, a failed
  mission, an oversize surface. Each is recorded and PPMA keeps running (§14 rule 11).
- Every component works end to end: doorbell, Ingestor, Commander, plans and timers, missions,
  delivery, `explain`.

Two gates, both required:

1. **Lint + unit and system tests on `fake` adapters**: `make check`, every PR (invariant 12).
   The fixed rules of §14 are tested here, each with a fake answer that tries to break it.
2. **The same system tests with real model calls** (`@pytest.mark.live`, headless Claude Code):
   run by hand or nightly, not in PR CI.

This replaces the scenario-trace criteria in #278 and suite#169 (comment there).

## 18. Rollout

- **Alongside, then replace.** v0 is built as new modules selected in `bootstrap` (a `--core v0`
  switch). The current pipeline stays untouched so the fixture take keeps working as the
  2026-10-21 fallback (ADR-0022 §5). After the demo, the old pipeline, the built-in inference and
  the byte-equal golden go together (#278).
- **Code layout (proposal):** `core/ingestor/` (gate, extract, jurisdiction, batch intake),
  `core/commander/` (wakes, call, plans), `core/surface/` (entries, rendering, primitives, verbs,
  categories; pure, replaces `core/memory/`), `core/plugins/` (registry over state records),
  `core/skeleton/`; `hyper_agent/ports/ask.py` and adapters under `hyper_agent/adapters/agents/`.
  Import-linter contracts restated in the implementing PR.
- **ADRs on acceptance:** one superseding ADR-0016/0018 (entries and surfaces); one replacing
  ADR-0017/0019 (Ingestor and Commander); amendments to ADR-0009 (two modules), ADR-0013/0017's
  scope rule (extension-only plug-ins), ADR-0008 (`ask` replaces the six ports), and ADR-0022
  (temporary). ADR-0021 is amended through #278. Invariant 9's wording changes (§11); invariant 11
  is unchanged.

## 19. Still open

1. **Category descriptions:** the first wording for the ten built-in categories, derived from
   ADR-0017's table. Drafted with the implementation; the owner reviews them.
2. **Batch session control in the demo:** the exact `/_demo` request that opens and closes a batch
   intake session around the history beat (§6.5), and the suite director's call to it.
3. **Default trim threshold:** 64k tokens proposed; the owner suggested up to 200k (§10).
4. **Prompts:** the task framing for each stage. They are adapter-independent text owned by the
   Core (the answer shapes) plus the plug-in descriptions; first versions come with the
   implementation.
