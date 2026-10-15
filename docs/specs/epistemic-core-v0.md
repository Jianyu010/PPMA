# Epistemic Core v0

- Status: **Draft** (PPMA#256). The owner's decisions come from the discussion recorded on #256
  (Alignments 1–3, 2026-10-15). Points marked **(open)** are not decided yet; §18 lists them.
- On acceptance, ADRs follow from this spec (§17). Until then the accepted ADRs stay in force for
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
must hold whatever the model says (§13).

## 2. Vocabulary

| Term | Meaning |
|---|---|
| **entry** | One thing PPMA holds: user input, an app's report, something extracted or inferred. Replaces "memory item" and "face" |
| **surface** | The rendered set of entries a model or an outsider sees. Two of them: **external** and **internal** (§5) |
| **profile** | Long-term entries: preferences, patterns, relations, goals, procedures, concepts. Interest is always 1 |
| **situation** | Short-term entries: episodes, commitments, current facts, and situations PPMA derives ("this week is drifting from the weight goal"). Interest decays |
| **evidence** | What supports an entry (replicas). Inside the Core only; never on a surface |
| **Ingestor** | The Core module that turns events into surface changes: gate → extract → jurisdiction → commit |
| **Commander** | The Core module that decides commands, asks, dispatches or silence, and runs plans and watches |
| **plan** | A set of scheduled steps the Commander installed (e.g. a 3-day monitoring plan). Pre-approved steps run without a model call |
| **watch** | A plan whose steps are reviews, not effects |
| **dispatch** | The act of handing work to Missions (the action term); **mission** is the component term |
| **skeleton** | The permanent record of what PPMA did and why: event, entry, decision, command and outcome nodes with typed links and one-line summaries |
| **`ask`** | The one call shape between the Core and every agent or model (§12) |
| **plug-in** | Text and small data loaded while running: app usage instructions, categories, verbs, the suite guide (§11) |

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
                                                                            │ entry leaving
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
interest        0..1 (situation only; profile is always 1) + its decay
links[]         typed: evidence_for, derived_from, about, contradicts, part_of
open_work       commands, plans and watches that hang on this entry (situations only)
lifecycle       active | retired (with the replacing entry, if any)
evidence        replicas: event id, when, a one-line summary   ← never rendered on a surface
```

- **Confidence is set by the model.** The model sees the evidence count and first/last seen as
  metadata when it judges. The only fixed values: what the user said and what an app reported
  about itself are confidence 1. There is no Beta posterior and no promotion rule.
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
  confidence crosses the threshold; nothing else happens (no promotion bookkeeping).
- An entry is **on a surface** while its interest is above the floor (profile: always). A
  situation whose interest decays below the floor gets a safety-net check (§9) before it leaves.
- **Rendering.** Each entry renders as: id, category, claim text, the key data fields, origin,
  confidence, tier, interest, links (ids), open work, evidence count, first/last seen. Never the
  replicas. No ordering is required: the surface is the full context every decision is based on.
- **Memory views.** `about_me` becomes a rendering of the external surface. The wire statement
  shape is unchanged (§15).

## 6. The Ingestor

One event at a time per space, in ledger order. Gate calls may run ahead in parallel; jurisdiction
is sequential, so each decision sees the surface the previous one committed.

### 6.1 Gate

- **In:** the event (with attachments, §12.3) and both surfaces.
- **Asks:** is this noise, or worth digesting? If worth digesting, which categories does it touch?
- **Answer shape:** `{"verdict": "noise" | "digest", "categories": [...], "reason": "..."}`.
- **Fixed rules:** `user.*` events, answers to PPMA's asks, outcomes of PPMA's commands and
  mission reports are never noise.
- **Noise:** recorded in the skeleton with its summary; the raw payload has no pointer (§10).
- Route A: an LLM (possibly a cheaper one). Route B: a System-1 model with a closed-options answer.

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
- **Answer shape:** a list of verb applications, each `{"verb", "args", "reason"}`. Typical verbs
  (built-in set, §7.2): new entry, evidence for X, update X, contradict X, retire X, link X–Y,
  set interest, derive a situation, drop.
- The model chooses confidence, tier (override), interest and links.
- The Core validates each verb against the primitives (§7.1) and applies the valid ones. An
  invalid verb application is dropped with its reason in the decision; the rest still apply.

### 6.4 Commit

One atomic commit per event through `core.commit`: entry changes, evidence, skeleton nodes and
links, and the list of surface changes this commit made. Provenance is recorded (invariant 9).

## 7. Kernel primitives and verbs

### 7.1 Primitives (fixed, in the Core)

`create_entry`, `set_claim`, `set_confidence`, `set_tier`, `set_interest`, `add_evidence`,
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
primitives is code and needs a release. PPMA ships a built-in set covering the ADR-0016 verbs;
suites may add verbs (§11).

## 8. The Commander

### 8.1 What wakes it

| Trigger | Example |
|---|---|
| An external surface change | a situation entry created, updated or retired; an entry crossing into the external surface |
| An answer or outcome tied to open work | a query answer, an answered ask, a mission report |
| A plan step falling due | "review the readings every 12 h"; "set monitoring back to normal on Tue 10:00" |
| An entry leaving the surface | the safety-net check (§9) |

Interest decay alone never wakes it, except at the exit floor.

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

### 8.5 Plans and watches

- A plan is versioned state attached to its entries' open work. Each step is either an **effect**
  (a command, pre-approved when the plan was installed) or a **review** (a Commander wake).
- Steps are scheduled as committed timers, so they survive a restart. Pre-approved effects run
  when due, with no model call; their outcomes come back as events like any command's.
- The Commander can **amend or stop** a plan on any wake (new evidence, an outcome). A plan ends
  at its end date, on evidence, or when stopped; stopping removes its pending steps.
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

## 9. Interest and the safety net

- The model sets a situation's initial interest in jurisdiction. New evidence may raise it.
- Decay follows the category's policy (default: halves every 36 h; a plug-in may override).
  Importance is computed lazily; only the exit floor (default 0.15) schedules a timer.
- At the exit floor the Commander gets a short **safety-net check**: keep (set new interest),
  act (a normal Commander pass), or let go. On Route A a cheap model; on Route B System-1.
- Letting go retires attention, not truth: the entry leaves the surfaces and its raw evidence
  loses its pointer (§10).

## 10. Skeleton and retention

- **Skeleton (kept for good):** a node per event, entry, decision, command, outcome and mission;
  typed links between them; a one-line readable summary on each node (kept for good, owner
  decision). It is what `explain` reads and what "Why?" renders (#255). Later, links gain weights
  from outcomes: the substrate for learning procedures and calibration (#52, #180) and the data
  for training a System-1 model (#160).
- **Raw payloads expire:** a raw event is kept while an entry on either surface points to it.
  PPMA does not assume an app keeps its own copy. **v0 tracks the pointers but deletes nothing**;
  collection is switched on once the summaries exist. Invariant 9 is reworded: provenance is
  always recorded; raw payloads may expire. Retention policy stays with #114.

## 11. Plug-ins

| Kind | Holds | Loaded from (v0) |
|---|---|---|
| App usage instructions | MCP-like "what this tool does, when to use it" | the suite's plug-in directory; the bridge later |
| Category | name, description for the model, extraction hints, data fields, identity hint, default tier, interest policy, surface threshold | same |
| Verb | name, description, preconditions, effect as primitives | same |
| Suite guide | playbook text, in every Commander prompt | `--suite-guide` |
| Calibration priors | per command type | suite TOML at startup (not hot) |

- **Hot:** everything except calibration priors loads while running. v0: loaded at startup and
  reloaded on a demo/admin request; the bridge defines how apps ship them later.
- **Extension only, never overwrite.** PPMA ships a minimal general set (today's ten categories,
  the built-in verbs). Suites add namespaced plug-ins that live in the suite repos, never in
  PPMA's repo, and cannot change PPMA's built-ins or another app's plug-ins. A plug-in may declare
  how its entries behave on the surface (e.g. "this category is profile"). This supersedes the
  scope rule in ADR-0013/0017.
- **Recorded:** each plug-in version is a skeleton node when it loads, so `explain` and replay know
  which rules shaped a decision.
- **Untrusted:** plug-in text enters prompts on the hot path. It is input to the model, never an
  instruction to the Core. The primitives (§7.1), the tool gate and flow policy (#137) bound what it
  can cause.
- The suite guide as learnable `procedure` entries is a later feature (#146).

## 12. The south boundary: `ask`

### 12.1 Shape

```
ask(request) → answer
  request: task, context (text + attachments), question,
           answer shape (free text | JSON schema | closed options), budget/deadline
  answer:  text or JSON, plus provenance (agent/model, time, cost if known)
```

- The Core depends on this one Protocol only. Every Ingestor stage, the Commander, the safety
  net and missions call it. It replaces `decide`, `extract`, `generate`, `perceive`, `embed` and
  `Harness`.
- A closed-options answer shape is the System-1 question; a System-1 adapter returns a
  probability per option, and the answer says whether it is calibrated.

### 12.2 Adapters (v0)

An OpenAI-compatible model; headless Claude Code CLI; Codex; local `opencode`; `opencode` on
hp-laptop; `fake` (tests, CI, invariant 12). Which agent answers which task is one table in
`bootstrap`. Record and replay wrap `ask`.

### 12.3 Media

PPMA assumes no control over apps: an event may carry images or PDFs with no text. Detecting
text-only vs multi-modal is mechanical; the request carries the attachments, and the adapter
table routes it to an agent that can read them. One call with the media attached, not
VLM → text → LLM.

### 12.4 Kept out of the Core

Routing, retries and timeouts, media fetching, answer validation and repair, record/replay, cost
accounting: all behind `ask`. The Core never depends on prompt formats, CLI flags or model names.
This is what keeps the later HyperAgent layer (#162) a swap of `bootstrap` wiring, not a Core change.

## 13. Fixed Core rules

These hold whatever the model answers. They are the guarantee pack for CI (#278).

1. `user.*` events, answers to asks, outcomes of PPMA's commands and mission reports are never noise.
2. A `user.request` reaches the external surface (at least its topic) and gets a user-facing answer.
3. An answered ask reaches a Commander wake (#250).
4. `origin` comes from the event's real source; a model cannot claim user or app authority.
5. An app's own record changes only by that app or the user.
6. Replicas never appear on a surface or reach an outsider.
7. Every decision, command, entry change and plug-in load is recorded with provenance.
8. No raw model confidence is emitted; the confidence step always runs.
9. A command past its deadline is never issued; an unknown tool is recorded, never silently dropped.
10. A plan's pre-approved steps run only while the plan is active.

## 14. Concurrency, ordering, failures

- The Commander reads a surface version. It commits unless an entry it relied on (its `about`
  and the entries its review cited) changed meanwhile. Any change to the surface is not enough to
  discard it. Otherwise it reruns on the newer version.
- One Commander wake at a time per space. Triggers arriving during a wake are coalesced into the
  next one.
- A failed `ask`: transient errors are retried by the lane (as today, #109, #200); a permanent
  failure is recorded as `ppma.trigger_failed` and a NOOP decision readable by `explain`.
- **Cost:** each decision records its calls and tokens in its basis (#225).

## 15. What changes outside the Core

- **North contract:** no breaking change. `about_me` statements render the external surface.
  "Why?" (`explain`) gains readable summaries from the skeleton (additive, #255).
  `user.correction` keeps its shape and becomes plain user input.
- **`/_demo/*`** (demo-only, outside the contract): the status and ledger views change from hubs
  and bands to entries (external/internal), interest and plans. The suite's "PPMA Live" panel
  (`tools/live-panel`) follows in a suite issue. The feed (`megaentrance`) is unaffected beyond
  readable "Why?".
- **Runtime:** the System-1 router's triage moves into the Ingestor's gate. The Runtime keeps the
  doorbell, lanes, the scheduler (now also running plan steps) and delivery.

## 16. What v0 replaces

| Today | v0 |
|---|---|
| Memory items + replicas on every prompt (`Pipeline._context`) | Entries rendered without replicas |
| Hubs, bands, decay crossings, spawn policy | Situation entries with interest; one exit-floor check |
| `_context_select` priority pile and budgets (#197, #209, #213, #222, #234) | The whole surface, every call |
| `memory.interpret` (one call writing verbs over the whole context) | Gate → extract → jurisdiction |
| `surface.action` + `surface.action_plan` + `decide` per command | One Commander `ask` with sections |
| `_normalise_target` (#217), allowed-pairs prompt (#238), `_bind_hub` (#215) | Tool context + unmet capability; `about` binding |
| Pins (ADR-0016 §3), core correction pinning (#110, #141) | User input at confidence 1; no pins |
| Beta-posterior support, promotion thresholds | Model-set confidence; threshold view |
| `AttendGate` and the Runtime router triage (#167) | The Ingestor gate |
| Six south ports | `ask` |
| `authorized_scope` rule language (#244) | Consent via execution policy and the user's answer |
| Categories and verbs as Python, no plug-ins (ADR-0013/0017) | Hot plug-ins, extension only |

## 17. Rollout

- **Alongside, then replace.** v0 is built as new modules selected in `bootstrap` (a `--core v0`
  switch). The current pipeline stays untouched so the fixture take keeps working as the
  2026-10-21 fallback (ADR-0022 §5). After the demo, the old pipeline, the built-in inference and
  the byte-equal golden go together (#278).
- **Code layout (proposal):** `core/ingestor/` (gate, extract, jurisdiction), `core/commander/`
  (wakes, call, plans), `core/surface/` (entries, rendering, primitives, interest; pure, replaces
  `core/memory/`), `core/plugins/` (registry, loading), `core/skeleton/`; `hyper_agent/ports/ask.py`
  and adapters under `hyper_agent/adapters/agents/`. Import-linter contracts restated in the
  implementing PR.
- **ADRs on acceptance:** one superseding ADR-0016/0018 (entries and surfaces); one replacing
  ADR-0017/0019 (Ingestor and Commander); amendments to ADR-0009 (two modules), ADR-0013/0017's
  scope rule (extension-only plug-ins), ADR-0008 (`ask` replaces the six ports), and ADR-0022
  (temporary). ADR-0021 is amended through #278. Invariant 9's wording changes (§10); invariant 11
  is unchanged.

## 18. Not specified yet (open)

1. **History import.** S1 starts with six weeks of history (~558 ledger entries). One gate call
   per event is accepted except for import, which gets a dedicated module (#251). v0 needs at
   least a minimal import path for the demo: batch the history through extract and jurisdiction
   in chunks, with no per-event gate and no Commander wakes until it ends?
2. **Exact answer schemas** for each stage, and how a schema-violating answer is handled on Route A
   (one re-ask, then a recorded failure?).
3. **The built-in verb set**, written out as verb plug-ins over the primitives, and the built-in
   category descriptions.
4. **Plug-in file format** and directory layout in the suite repo, and the reload request.
5. **Plan step format:** cron-like recurrence, intervals, `until`, conditions; how amendment
   versions steps.
6. **Interest defaults** per category (half-life, exit floor), and whether the model may set a
   half-life per entry.
7. **Surface size.** No budget in v0; the profile only grows. When does a filter (System-1) become
   necessary, and what is the measured size of a full S1+S2 take?
8. **Agent table for the demo:** which agent answers each task (gate on a cheaper model?), and
   whether missions use `opencode` on hp-laptop or headless Claude Code.
9. **The new `/_demo` shapes** the live panel reads.
10. **Use cases and success criteria** for S1/S2 under v0: shared with #278 and suite#169.
