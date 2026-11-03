# Epistemic Core v0

- Status: **Accepted** (2026-10-16, owner) through ADR-0025 (entries and surfaces) and ADR-0026
  (the Ingestor, the Commander, `ask`). The owner's decisions come from the discussion recorded on
  #256 (Alignments 1–3, 2026-10-15) and the review of this spec's first draft (2026-10-16). §19
  lists what is still open; §12 of the implementation plan lists where the code deviates.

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
                                        1 gate         (sees a surface slice)│
                                        2 extract      (sees the event only)│ commit
                                        3 jurisdiction (sees a surface slice)│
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
until           situation only: when it is expected to leave the surfaces (the model's, else the
                Core's default of a week, §9; a Core default is marked `until_default` and rule 16
                never reads it as a deadline someone stated)
links[]         typed: evidence_for, derived_from, about, contradicts, part_of
open_work       commands and plans that hang on this entry (situations only)
lifecycle       active | retired (with the replacing entry, if any)
times           first seen, last seen, last changed
handles[]       per reporting app: its item id, container, changeable (ADR-0046; Core-set only)
evidence        replicas: event id, when, a one-line summary   ← never rendered on a surface
```

- **One item, several apps: one entry with each app's handle** (ADR-0046, #1319). An app event
  whose payload names an item (`id`) gives a handle for `(app, id)`, with `changeable` from
  `writable` (else `ppma`) and the container from `calendar` or `list`. After the verbs the Core
  puts it on the entry the event's record landed on (`core/ingestor/handles.py`): new (`own`),
  chosen by the identity redirect (`identity`), bound by the model's applied verb (`model`) or
  rule 20's (`rule-20`); of several, the one naming the item, else none (noted). One handle is on
  one active entry: placing it takes it off any other, and an observe of a handled item that
  restates it (same category and identity, no shared field differs) reinforces the entry holding
  it. A removal report (`*_removed`, `*_deleted`, `gone: true`) drops that app's handle; the
  entry retires only as rule 10 allows. The claim, origin and `source_app` stay the first app's
  (rule 5); another app changes only its own handle. An app's own attested record of an item an
  entry already holds that app's handle for, which does not restate the claim, updates that
  entry instead of adding a second one for one item (#697, `applying`
  `_handle_update_redirect`): a situation's value is overwritten in place (`replace`), a profile
  entry is superseded into a new one (`supersede`), the model's own creations never refused. Not
  when the record carries a link (a contradiction keeps both entries for rule 11 to mark the
  challenge), not when another app addresses the item too (two apps reporting it differently
  disagree, and rule 11 settles that), and not when the entry would move between tiers. An entry
  stored before handles reads as
  one handle derived from `source_app` and `claim.data`, never written back. #1092's read-only
  sentence stays on the claim only while no other app's handle may change the item; the handle
  carries each app's read-only copy.

- **Confidence is set by the model.** The model sees the evidence count and the times as
  metadata when it judges. The only fixed values: what the user said and what an app reported
  about itself are confidence 1. There is no Beta posterior and no promotion threshold.
- **No interest score.** How interesting an entry is, the model judges from content and times.
  The only mechanism is `until` (§9).
- **No pins in v0.** The user does not edit memory directly. A `user.correction` is user input
  at confidence 1, and the model weighs it like any input. The one exception is a correction
  that names its statement and an `action` (*What PPMA knows*, #1032): the Core applies it
  itself (§14 rule 18, ADR-0025 Amendment 2, accepted), and the user entry it leaves is
  protected by rule 5's user half. That is the thin "review and edit the surfaces" layer over
  the user-input / PPMA-inferred split the UIs already show. Invariant 11 (the apps'
  execution-policy entries) is unchanged.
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
  confidence, tier, `until`, links (ids), handles (`app`, `id`, container, `changeable`), open
  work, evidence count, times. Never the replicas.
  No ordering is required: the surface is the full context every decision is based on.
- **No budget.** The surface is kept small by design (no replicas, entries leave when they stop
  mattering), never by a hard cap on what a call may see. Size has a trigger instead (§10).
  Four kinds of ask read a slice instead of the whole surface, all picked by the same
  deterministic ranking: the gate, closest to the event under `GATE_SLICE_TOKENS` (§6.1, #950);
  the stages that create entries — jurisdiction, burst, batch and the one-ask intake — closest to
  the events and records under `JURISDICTION_SLICE_TOKENS` (§6.2a, §6.3, #1114); the Commander's
  decide ask, closest to what woke it under `DECIDE_SLICE_TOKENS` (§8.2, #1244); and the exit
  check, the neighbourhood of the entry whose `until` passed, under `EXIT_SLICE_TOKENS` (§9,
  #1169). A surface within the budget is still read whole. Extract is uncapped.
- **Memory views.** `about_me` becomes a rendering of the external surface. The wire statement
  shape is unchanged (§16).

## 6. The Ingestor

One event at a time per space, in ledger order. Gate and extract calls may run ahead in
parallel; jurisdiction is sequential, so each decision sees the surface the previous one
committed. App events that arrive together go further: their gate and extract run before the
ingest lock and their jurisdictions are asked once, as a burst (§6.3a, #859).

### 6.0 Reading the event's own resources first (ADR-0036)

Before the gate, an app event that names a picture or PDF of its *own* app (`{app}://…` with an
`image/*` or `application/pdf` type, from the reference or the manifest's `ResourceDecl`) is not
read yet. The Core issues one `resources.read` per such resource (at most 4, a 2-minute deadline)
and holds the event (`intake/held/<event_id>`); no model is asked and no work record is written.
Each answer is kept in the file store (`files://sha256/<hex>`); a failed or silent read is noted.
When every read is in, a resume timer (`intake_resume:<event_id>`, due now) runs §6.1 to §6.4 on
the event with each read resource re-pointed to its stored file, and deletes the hold.

### 6.1 Gate

- **In:** the event (with attachments, §13.3) and both surfaces — as a relevant slice under
  `GATE_SLICE_TOKENS` (#950, prompts doc §1), not the whole surfaces.
- **Asks:** is this noise, or worth digesting? If worth digesting, which categories does it touch?
- **Answer shape:** `{"verdict": "noise" | "digest", "categories": [...], "reason": "..."}`.
- **Fixed rules:** `user.*` events, answers to PPMA's asks, outcomes of PPMA's commands and
  mission reports are never noise. The Core does not send them to the gate; they go straight to
  extract with all categories (a `user.*` event that answers no command to §6.2a's one ask
  instead, #858).
- **Outcomes** (#297) live on their command's work record (§8.2), which the Commander sees; they
  become entries only when they can change a belief about the user or their world. The answer to
  one of PPMA's own queries (a tool declared `effect: none`, or `resources.read`) and an
  `expired` or `failed` outcome reach no model: they leave a skeleton node and a wake, no entry.
  A `ui.notify` or `ui.deliver_brief` its app reported `executed` on its own (`auto`) with no
  result or detail also reaches no model (#688), and leaves a skeleton node, answered work and
  calibration label **without** a wake (#721): its only news is that the notice was shown.
  The next substantive wake may see and settle that work (§8.2). Judgment and every commit run
  under the space's ingest lock (a plain app event's gate and extract run before it, §6.3a); an
  event of an urgent lane (a user waiting) is let in before queued background work, and an
  import's close lets it in between two chunk commits (#688).
  Any other outcome (an executed effect, a rejection or modification, an answer to a `ui.ask`)
  goes to extract with the command it answers (`COMMAND`), and jurisdiction runs only when
  extract found something beyond the command having run. A `ui.ask` answer is the user's own
  words: extract is asked for what it says, and jurisdiction always runs.
- **Noise:** recorded in the skeleton with its summary; the raw payload has no pointer (§11).
- Route A: an LLM. Route B: a System-1 model with a closed-options answer.

### 6.2 Extract

- **In:** the event (with attachments) and the descriptions of the categories the gate picked.
  **No surface (but see §6.2a).**
- **Asks:** extract records for each category; report any other categories present.
- **Answer shape:** `{"records": [{"category", "text", "data"}], "other_categories": [...]}`.
- Extract never resolves identity (which Alex, "the usual run"). Jurisdiction does that.
- An attached picture is looked at: extract names what it shows in the record's `text` and under
  `data.seen`, and estimates no numbers the event does not give (§13.3, #370).
- **One call by default.** A category plug-in may ask for its own call (e.g. a different agent).
  A non-empty `other_categories` triggers one second pass with those descriptions.

### 6.2a One call for the user's own words (#858)

- A `user.*` event that answers no command (`command` is `None`) and resumes from no gate
  checkpoint is asked **once**, task `ingest.intake`, instead of extract then jurisdiction.
- **In:** the event (with attachments), a relevant slice of both surfaces under
  `JURISDICTION_SLICE_TOKENS` (#1114, prompts doc §3), the verbs and the categories (full
  descriptions; every registered category is offered, since a user event skips the gate). There
  is no `RECORDS` block: a verb's `record` argument indexes the answer's own `records` list.
- **Answer shape:** records plus what they do to memory in one answer —
  `{"records": [...], "other_categories": [...], "apply": [...], "deviations": [...]}` — with no
  `unplaced` (rule 12: the user's own words are never a response PPMA must place).
- The Core still drops records of unknown categories with a note, remaps each application's
  `record` index to the kept list (dropping an application whose record was dropped), and notes
  `other_categories` without a second pass: every registered category was offered already.
- **Why:** one ask instead of two halves the latency the user feels on their own words —
  measured 6.8 s vs 12.7 s p50 on the same requests (offline replay, DeepSeek-V4.1-Flash;
  issue #858) — with the same results.
- **What keeps two calls:** app events, outcomes (a `command` is set), continuations resuming
  from a gate checkpoint, and imports (batch intake). An app event's jurisdiction may still be
  one shared ask over a burst (§6.3a). A permanent failure of the intake ask
  fails the whole ingestion for good, and rule 2 still surfaces a `user.request`.

### 6.3 Jurisdiction

- **In:** the extracted records, a relevant slice of both surfaces under
  `JURISDICTION_SLICE_TOKENS` (#1114; prompts doc §3 — the entries closest to the records, plus
  the entries PPMA has work open on, the entries that hold work and the entries that hold the
  handle of an item the ask names (ADR-0046), packed first and uncapped, then the durable
  `profile` tier, which takes half the slice at most; a surface within the budget is read whole,
  stable layout and all), and the descriptions of the registered verbs.
- **Asks:** what does each record do to memory? Also: what in this deviates from what PPMA holds?
- **Answer shape:** a list of verb applications, each `{"verb", "args", "reason"}` (verbs: §7.2).
- The model chooses confidence, tier (override), `until` and links.
- The Core validates each verb against the primitives (§7.1) and applies the valid ones. An
  invalid verb application is dropped with its reason in the decision; the rest still apply.
- **Same identity reinforces, except an overwrite** (#389, #697): before applying an
  `observe`, the Core compares its record's identity with active entries of the same category
  and requested tier. Two ordinary same-identity observations reinforce, keeping evidence and
  provenance, when overlapping nonidentity fields do not disagree. Benign links such as `about`
  do not force a duplicate. An explicit `contradicts` link remains an `observe` so rule 14
  may supersede an earlier user-owned claim; a user never silently retires an app-owned one.
  Profile and situation observations are never merged across tiers, even if the other tier has
  a stronger identity match. An existing same-tier situation may refresh its `until`.
  A profile observation with `until` stays invalid under the primitive contract (§9); the
  Core reports it rather than silently inferring a new scope. Categories whose default tier
  is not profile do not take the generic identity redirect (#389).
  **Held work wins first** (#792, ADR-0039): an observation naming the `work` of a holder-bearing
  entry always reinforces that entry before overwrite/scope rules apply. The holder never
  moves to another entry, and its protected claim/tier/expiry never changes through this path.
  As before, a stronger app or user origin than the matched unheld entry keeps an `observe`,
  so evidence folding cannot silently downgrade provenance. The matcher reads working entries
  and the Core enforces the rule regardless of the model answer.
- **Responses PPMA cannot place** (#262, ADR-0032): single-event jurisdiction also answers
  `unplaced`, what the event takes for granted that PPMA did (a reply to an invitation, an answer
  to a question) when neither surface nor the open work shows it. On an app event (never a
  `user.*` event, an outcome or a mission report), the Core marks every entry the event created
  `unplaced` (`{presupposes, app}`), or creates an `episode` situation that carries the mark when
  it created none (its claim is what the event says: its records, else its summary), and the
  commit wakes the Commander (wake kind `unplaced`). The mark is
  committed state, rendered on the entry; it is never cleared in place: an entry that supersedes
  it (the user or a record accounted for it) starts placed. Batch intake does not ask it.
  An `unplaced` item that is blank, a placeholder, only a "no" ("none", "There is nothing
  unplaced") or a "no" followed by its reason ("nothing — the user did it") names nothing and is
  dropped (#1282; "no invitation was sent" still names a finding), and an
  event whose type its app declares `responds_to_ppma: false` is never marked (ADR-0032
  Amendment 3, #1278).

### 6.3a One jurisdiction per burst of app events (#859)

App events often arrive in bursts (a sync, a batch of notifications), and one jurisdiction call
over all their records answers what several calls in a row would — measured offline
(DeepSeek-V4.1-Flash, issue #859): 22.4 s vs 41.5 s for three events, with the same verbs,
deviations and `unplaced` attribution. User events never join a burst: they stay one at a time,
urgent first, on §6.2a's one ask (#858).

- **Eligible events.** A plain app event on the ordinary path: not a `user.*` event, not a
  `command.outcome`, not an `app.holder` fact, not a first `ok` stream status, no checkpointed
  progress, not held for its picture reads (ADR-0036), not an import marker or member, and the
  early-wake setting off (`PPMA_FAST_EVENTS=on` keeps today's path). Everything else is
  unchanged.
- **Prepare before the lock.** The event's gate (on the surfaces as they are) and extract run
  *before* the space's ingest lock, so app events that arrive together prepare in parallel. A
  prepare that ends in a final proposal (the gate says noise, or a stage fails for good) is
  committed alone under the lock, as today; noise never joins a burst.
- **Ordering.** Each eligible event registers in a per-space registry with its ledger `seq`
  before it starts preparing. The first caller to take the ingest lock gathers every `ready`
  event whose `seq` is lower than the lowest `seq` still `preparing` (at most 8, in `seq`
  order) and judges them as one burst; a caller whose own event is not among them releases the
  lock and waits. A later event is never judged before an earlier one of the same space, and an
  event taken by another holder's burst is never handled twice: its call returns that burst's
  `Handled`.
- **The ask.** One `ingest.burst_jurisdiction` over two or more prepared events: the
  single-event jurisdiction framing plus a burst addition, `NOW`, §6.3's slice of both surfaces
  (picked for every event of the burst at once, #1114), an `EVENTS`
  block (each event's id, type, app, time and gate summary, in the order they happened), all
  the records indexed across the burst (each naming its `event_id`), the verbs and the
  categories, with one output budget. A burst of one asks exactly today's `ingest.jurisdiction`
  — byte-identical request. The answer carries `apply` and `deviations` as ever, and
  `unplaced` per event (`{event_id, what}`).
- **Applying.** An application bound to a record acts as that record's event's actor, else as
  the first event's (like a chunk's rules); each event's `unplaced` items mark the entries its
  own event created.
- **One commit.** The burst is judged under the lock, committed once and followed by the
  post-entry hooks once. The commit writes the burst's decision for the first member and, for
  every other member, a decision record naming that member as its trigger, plus every member's
  durable progress record — so a restart owes no member its intake.
- **Failures.** A permanent failure of the burst ask (an answer-shape failure included) judges
  each member alone, in `seq` order, under the same lock hold, each with its own commit —
  today's path. Any other exception releases the members to handle themselves and re-raises
  for the holder.
- **Urgent work still goes first.** The ingest lock is unchanged (§6.1): a user event queued
  during a burst's judgment is let in before it.

### 6.4 Commit

One atomic commit per event through `core.commit`: entry changes, evidence, skeleton nodes and
links, and the list of surface changes this commit made. Provenance is recorded (invariant 9).
With the early wake on (`PPMA_FAST_EVENTS=on`, off by default) an event's handling is one commit
**per trigger** — the gate commit and, later, the commit that finishes the ingestion it owed
(`ingest/<event_id>`) — and never two commits in one call
(docs/adr/0026-ingestor-commander-and-ask-replace-deliberation.md, Amendment 1, #405).

### 6.5 Batch intake (history import)

A large batch of events, such as the history a user brings in, takes its own path through the
Ingestor:

- **No gate.** Every event in the batch is processed.
- **Chunking.** Events are sorted by `occurred_at` and packed into chunks under a size target
  (default 60k characters of rendered events). **An event is never cut**: one that exceeds the
  target alone forms its own chunk. A chunk boundary prefers a change of day, so events of one
  day stay together when they fit.
- **Per chunk:** one extract call over the chunk (all categories), then one jurisdiction call
  with the chunk's records and §6.3's slice of both surfaces as they stand after the previous
  chunk (#1114), then one commit. Patterns across the whole history can form because each chunk
  sees what the earlier chunks committed.
- **No Commander wakes during the batch.** When the batch ends, the Commander wakes once, with
  "batch intake finished" and the surface as it stands.
- Batch intake is entered only through an **import** (§6.6). The dedicated import module (#251)
  grows from this path.

### 6.6 Import

PPMA owns a thin import layer. Anything handed to PPMA as a bulk, past or present, is an
import: app histories now, and later whatever the user uploads (documents, photos, exports) that
a multi-modal model can read. Two input paths will use it: the PPMA app ("import to PPMA"), and
the bridge, through which an app can export to PPMA directly (#137). The demo uses it for the
apps' histories.

**It stays on the one ingestion path** (invariant 2): an import is a session of ordinary messages
on `POST /v0/spaces/{space}/messages`, grouped by `correlation_id`. A new reserved namespace,
`import.*`, carries the session (an additive contract change; §16):

| Message (app → PPMA) | Payload | Meaning |
|---|---|---|
| `import.started` | `import_id`, `source` (what is imported, free text), optional `expected` count | Opens a session. Its `correlation_id` is the `import_id` |
| any app event with `correlation_id = import_id` | the app's own type and payload | A historical fact, e.g. last month's `diet.meal_logged` |
| `import.item` | optional `text`; `resources` on the envelope (`ResourceRef`: URI + media type) | Material with no app event type: an uploaded file, a note, an export |
| `import.finished` | `import_id`, optional `count` | Closes the session; batch intake runs |

| Message (PPMA → app) | Payload | Meaning |
|---|---|---|
| `ppma.import_progress` | `import_id`, chunks done / total | On the importing app's `/stream` |
| `ppma.import_finished` | `import_id`, counts (events, entries created), failures | Ends the session |

- **PPMA side.** The doorbell records each message as usual and holds those with an open
  `import_id` for batch intake instead of the per-event path. `import.finished` (or a configurable
  idle timeout, default 10 min, which closes the session with a recorded note) starts the chunks
  (§6.5). An `import.item`'s resources are fetched like any attachment (§13.3): `data:` URIs inline
  in v0; other schemes as the fetcher supports them.
- **Demo.** The suite director wraps the history beat in `import.started` / `import.finished` with
  one `correlation_id`. That is a small director change; the apps are unchanged.
- **Not in v0:** a file upload route (the PPMA app will need one for large files), and resuming an
  interrupted import.

## 7. Kernel primitives and verbs

### 7.1 Primitives (fixed, in the Core)

`create_entry`, `set_claim`, `set_confidence`, `set_tier`, `set_until`, `add_evidence`,
`add_link`, `remove_link`, `retire`.

The primitives enforce the only memory rules:
- An entry stated by an app about its own record (`origin: app`) can be changed only by that app
  or by the user, and retired only by that app; the Core lets go of it only once its `until` has
  passed, and never brings that `until` forward (rule 10, ADR-0025 Amendment 1, #1122). One
  exception, once, by the owner's decision on #1148: the startup migration
  `core/facade/episode_until.py` gives each existing app `episode` with no `until` one, as a
  situation, at first seen + 7 days (`primitives.owner_backfill_until`).
- A contradicted entry is not removed: of the user's explicit correction (an entry a
  `user.correction` shaped) and apps' records joined by an active `contradicts` link, the claim
  stated last (`times.stated`: made, or changed to something else; evidence never moves it)
  prevails, and every surface marks the other `challenged` with `by` and a note (rule 11,
  `core/surface/challenges.py`, derived, never stored, #1143). A user's wish (`user.request`)
  and PPMA's own extractions and inferences mark nothing. A user's entry that contradicts an
  app's record gives way (`give_way`) only to that app stating its record anew after it.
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

The **built-in set is today's ten categories** (ADR-0017 §3a, `core/memory/categories.py`). All
ten stay: each has a boundary the others don't cover. The description column is the text the
model reads (extract and jurisdiction); the identity hint helps jurisdiction match an existing
entry and is not a deterministic merge rule. Promotion, TTL, salience and pin policies go.

| Category | Tier | Description (what the model reads) | Identity hint |
|---|---|---|---|
| `fact` | per entry | The current value of something in the user's world: a measurement, status, setting or attribute. It has one value now and can change. *Weight 78.4 kg; lives in Berlin.* Not something that happened (`episode`) or a target (`goal`). | subject, attribute |
| `goal` | profile | An aim with a measure and a target, usually set in the app that owns it or by the user. *70 kg by Dec 31; B+ in physics.* Not a scheduled obligation (`commitment`) or a liking without a measure (`preference`). | owner, source, goal id |
| `preference` | profile | What the user wants or likes better, stated by the user or shown by repeated choices between options. *Prefers morning runs; avoids meetings before 10.* Not what the user merely tends to do (`pattern`). | person, dimension, context |
| `pattern` | profile | A regularity in what the user actually does, seen across many occurrences. *Runs Mon–Sat around 07:00; reviews the night before quizzes.* Not a stated wish (`preference`) or one occurrence (`episode`). | subject, behaviour, context |
| `relation` | profile | A lasting link between the user and a person, place or thing, or between two of them. *Alex is a tennis partner; Lin is the lab partner.* | subject, relation, object |
| `commitment` | situation | Something the user or PPMA is obliged to do or attend, with a time. *Tennis with Alex Sat 14:00; problem set due Fri.* Not an aim (`goal`) or something already done (`episode`). | owner, what |
| `episode` | situation | Something that happened, at a time. *An over-target lunch; a heart-rhythm anomaly at 02:14; a failed quiz.* Not a current value (`fact`) or a regularity (`pattern`). | source, occurrence |
| `decision` | situation | A settled choice between options, with its reason, that later reasoning should build on rather than reopen. *Saturday tennis chosen over Sunday; elective Physics 201 chosen.* Not the act itself (`episode`) or what it schedules (`commitment`). | owner, question |
| `procedure` | profile | How to act: when something happens, do or check something, possibly across apps. *On a third over-target meal in a week, ask for the energy gap and plan recovery runs.* Not what the user does (`pattern`). | trigger, action |
| `concept` | profile | A piece of knowledge the user is learning or working with, independent of the user's own state. *Gauss's law; aerobic endurance; the thesis's main argument.* | name |

## 8. The Commander

### 8.1 What wakes it

| Trigger | Example |
|---|---|
| An external surface change | a situation entry created, updated or retired; an entry crossing into the external surface |
| An answer or outcome tied to open work | a query answer, an answered ask, a mission report, a command that went silent; not a plain shown notice (§6.1, #721) |
| A plan step falling due | "review the readings every 12 h"; "set monitoring back to normal on Tue 10:00" |
| An entry's `until` passing | the exit check (§9) |
| Batch intake finished | §6.5 |
| A plan out of step with what it is about | a plan whose entry was replaced or ends before its next step; a user's dated commitment with nothing keeping it — kind `plan_check` (§14 rule 16, #909) |

### 8.2 The call

- **In:** the external surface (a slice of it past `DECIDE_SLICE_TOKENS`, §5, #1244), what woke
  it, the tools (manifests, app usage instructions,
  standard `ui.*` commands), the suite guide (plug-in text), the recent asks and the recent
  failed or rejected commands and dispatches.
- **One `ask`**, with sections: a short review, then a typed plan:
  ```
  {"review": "...",
   "commands": [{"target", "type", "args", "about": [entry ids], "premises": [ids],
                 "confidence", "reason", "expires_at"}],
   "dispatch": {"goal", "context", "tools", "difficulty", "budget", "about": [entry ids]} | null,
   "plans":   [{"op": "install"|"amend"|"stop", "plan_id", "about", "steps": [...], "ends"}],
   "silence": "reason, when nothing is done"}
  ```
- No separate scoring call and no second gate: if the model issues a command, it goes out.
- `about` binds each command, dispatch and plan to the entries it serves. Answers come back to
  those entries' open work, and the next wake continues the plan instead of re-deriving it (#254).
- `premises` names what must be true for a command to be right: entries or open work. Each must
  resolve to an active, placed entry, a work record in view, an answered ask, or a `user.request`
  among the events that woke the decision (#1695: the request is shown on its wake, §14 rule 2,
  so its event id is a premise and an `about` even when intake kept a fact from it and no entry
  or work record holds it); a command with one that does not is withheld as unmet with the
  premise named (#262).
- **A menu line is a pointer, not the entry** (#1767 A10–A12). When the ask can say what it put
  in front of the model — the read set of the menu reading, `PPMA_SURFACE_MENU` on — an effect
  whose `about` or `premises` name an entry that was only listed in the menu is withheld as unmet
  with the entry named: the decision neither reads the preview as the entry nor turns the gap into
  a second business ask, and the work is reported as not done. Only ids the ask *listed* are
  refused; one it never mentioned keeps the rules above. A `ui.*` command is not refused for it:
  asking or telling the user changes nothing in an app, and the user is the authority on their own
  memory. A whole or sliced surface declares no read set, and then nothing is withheld on these
  grounds — the absence of a declaration is not evidence either way.
- An `expires_at` the Commander sets for a `ui.ask` is capped at the expiry policy's lifetime for
  it (24 h by default, ADR-0011): the desktop question window closes at the expiry it is given
  even while the feed cannot be read, so a model may shorten a question's life, never stretch it
  (#1043). The cap is counted from the clock the decision is **made** on, not the one the wake
  started on, so a model that thought for hours does not spend hours of the owner's window. Other
  commands keep the deadline they are given; none at all gets the policy's. A command whose
  `expires_at` has already passed when it would be issued is withheld rather than sent (ADR-0011:
  an app could only ever answer it `expired`), and that is read at the commit (#1767 A23).
- **Open work** (#377) is the Commander's record of what PPMA did and what came of it: one record
  per issued command or dispatch, written by the facade (never a model) and never on `about_me`.
  Its status is `open`, `answered` (an outcome or report came back), `silent` (the deadline passed
  with no outcome, ADR-0011) or `settled`. Except for a plain shown notice (§6.1, #721),
  an answer or silence wakes the Commander with that record in `WOKE_BY`; a plain shown notice
  stays `answered` and appears in `OPEN_WORK` on the next substantive wake instead. Every record
  not yet settled is in `OPEN_WORK` and in its entries' `open_work`. On a Commander surface the
  entry's item is only a pointer (kind, id, title, status, since); `OPEN_WORK` carries the full
  record and answer once, so a dispatch about many entries cannot repeat its answer on every line
  (#2296). The exit check's `ENTRY` still shows the entry's own work with answers. The decision
  that saw a finished record (`answered` or `silent`) settles it, unless
  work of the decision that issued it is still open, so the answers a held mission waits for
  stay together (§8.6). The skeleton keeps every record for good.
- **Asked before** (#690): a settled `ui.ask` record keeps its question, and every decide sees
  `ASKED`, the asks of the last 14 days with how each ended (`answered`, `dismissed`, `expired`,
  `silent`), so a question the user answered, put off or left unanswered stays closed across
  wakes. Silence and a dismissal are answers: the Core withholds as unmet a new `ui.ask` that
  repeats one of those (its question shares three content words, most of the shorter one's; on an
  entry that ask served, two and half), with the earlier ask named. Sharing an entry alone is not
  a repeat.
- **Suggested answers** (#1045): an answered ask keeps the user's answer text too (`ASKED` shows
  it), and a `ui.ask` whose question is similar to one answered before — the same repeat measure,
  the looser overlap on a shared `about` entry, or the same question shape about another item
  (quoted titles, links, `#refs` and numbers set aside) — offers those past answers as quick-choice
  `options` (at most three, `allow_free_text` kept true). Each past answer scores per ask: its
  question's word overlap times an exponential recency decay (half-life 30 days), summed per
  answer over its asks and grouped case- and whitespace-insensitively (the latest original
  wording kept), so an answer used often long ago loses to a rarer one from this year; one prior
  similar answer is enough. The framing tells the model to offer them itself — it may drop ones
  that no longer fit and reorder — and the Core fills them in when the model sends none: the
  strings are the user's own earlier words, never the Core's, and options the model gave are
  left alone.
- **Recent failures** (#1046): every decide sees `RECENT_FAILURES`, the commands that came back
  `failed` or `rejected` and the dispatches that ended other than `completed` of the last 14
  days (the window first, then the cap, so newer successes never crowd a failure out), at most
  eight, newest first, each with the tool or mission goal, when, the entries it served and a
  short reason. A failed `ui.notify` or `ui.deliver_brief` is listed (the user was not told). An
  answered ask is not a failure (`ASKED` shows it), and neither is
  an expired, dismissed or silent command: the block is the evidence for the framing's ask
  bullet (prompts doc §5), and rule 17 reads the same records.
- **Effect notices** (#1091): a notice may say something is done only after its
  `command.outcome` says `executed`. In a decision that issues an effect command, the Core
  withholds a model-written `ui.notify` or `ui.deliver_brief` about the same work (the same app,
  or the PPMA inbox naming a shared `about` entry or none): the effect has not run yet, and the
  notice is withheld before any rule 2 or rule 12 bookkeeping counts it as told. When an effect
  or claim (a rule 15 hold change) on the same work is withheld instead, the model's notice would
  announce work PPMA is not doing ("I'm taking it on", #1765): it is withheld too, and the Core
  sends one plain-words `ui.notify` per withheld command ("I did not go ahead") naming the app,
  the tool and the kind of check that stopped it (privacy settings, someone else's hold, or
  another check), never the command's content or the reason's labels. A claim that went out
  leaves its notice alone, and a notice beside no effect or claim is unchanged. When a command
  the user chose comes back `failed` or `rejected`, the Core sends one plain-words `ui.notify`
  that names the user's own chosen answer and the app, says the app did not confirm the change and how to go on (never the app's error text).
  "Chose" is read from the work record: the decision that issued the command woke on an
  answered ask (`answers_to`); a later command on the same work, issued on another trigger, is
  not told as their choice. `RECENT_FAILURES` is about asks, not notices.

### 8.3 Tool choice

The model gets MCP-like context for every tool, with the app's usage instructions. There is no
cosine matching and no repair step. A command naming an unknown (target, type) is **recorded as
an unmet capability** and stays visible. It is never dropped silently, and it never drops the
other commands of the same decision (#248).

An item an app can read but not change reaches its entry with that fact in plain words and
`changeable: false` in its data (`eventkit` items outside PPMA's own calendar; #1092). The
Commander is told to plan around it: never move or remove it, and never offer PPMA doing so as a
`ui.ask` option. A deterministic guard backs this up: a move/remove command bound to such an
entry, or naming its item id, is withheld as unmet with the reason; so is an ask whose question
or options offer moving or deleting it. The way forward is adding the new event to PPMA's
calendar and asking the user to change the original themselves.

The newest report wins (#1123). An app event with an item `id` and a boolean `writable` (or
`ppma`) is a changeability report. When the event is recorded, before any lane takes it in, the
Core keeps the newest report per app item in `SYSTEM_SPACE`
(`changeability/<space>/<app>/<item id>`, the id case-folded).
Intake applies that newest report in place of an older one it reaches later (a lagging lane, a
re-read), and the Commander's view shows each entry naming the item as the newest report says,
however far intake lags behind. An entry changes only when its mark flips.

### 8.4 Confidence on commands

Each command carries the model's confidence. It passes through a **confidence step** before it
is emitted (invariant 10): on Route A it is replaced by the suite's declared prior per command
type (`FixedCalibrator`, ADR-0022 §4), which `LearnedCalibrator` then moves by the space's judged
outcome labels per (phase, origin, app, type) and raw-confidence band, keeping the prior exactly
until a bucket has enough labels (#821; ARCHITECTURE.md "Confidence"); on Route B a System-1 model
answers it, calibrated on outcomes (#52, #160). The apps' execution policy decides auto vs ask from it (ADR-0006).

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
(the `authorized_scope` rules of #244 go): a dispatch that follows the user's answer keeps that
answer on its work record (`answers_to`), and the effects the mission's report leads to act only
on what the answer named (rule 22). Long-lived missions and injecting updates into a
running mission come later (#170, #279).

A mission does not start before the answers its decision asked for (#252). When one Commander
answer issues a query (a tool declared `effect: none`, or `resources.read`) or a `ui.ask` and
also a dispatch, the dispatch is not queued (a query already past its deadline does not count:
the Core withholds it, so no answer would come): it is recorded as unmet ("held until the answers … are in"), and the
answers wake the Commander, which dispatches with them in `OPEN_WORK`.

## 9. `until` and the exit check

- Jurisdiction sets a situation's `until` when it creates or changes it. New evidence may move it.
  A situation a pass leaves without one gets the Core's default end, a week on
  (`DEFAULT_SITUATION_TTL`, #1279): only `until` lets a situation go, so one with none would never
  leave, and held work (rule 9) and an app's own record (rule 10) keep their own end. The Core
  marks its default `until_default`, and rule 16 never reads a marked end as a deadline someone
  stated: a commitment the user made without a date still gets a horizon from the Core, and the
  check reports it uncovered, or a plan about it stale, only on an `until` the model or the user
  gave. Situations already open when #1279 reached the install get the same marked default once at
  start (`core/facade/default_until.py`).
- When `until` passes, the Commander gets a short **exit check** with the entry and the
  neighbourhood of the surface closest to it (§5, `EXIT_SLICE_TOKENS`, #1169):
  keep (a new `until`), act (a normal Commander pass), or let go (the entry leaves the surfaces).
  On Route A a cheap model call; on Route B System-1.
- The check asks a **closed choice** (#154, prompts doc §6): keep for an hour, a day or a week,
  act, let go, or `unsure`. A closed answer is what makes it a System-1 ask, and the ask carries
  a deadline of its own (five seconds). An abstention, a refused slot or a failed call is
  answered by the deterministic rule — keep the entry for 24 hours, recording a failure when the
  ask failed — because S1 never waits: the entry is safe either way, and a missed check is one
  day, not a delayed lane. The Core owns the horizons and the rule; HyperAgent only guarantees
  the slot and reports what happened (ADR-0028 §7).
- Letting go retires attention, not truth: the entry is retired with the reason, and its raw
  evidence loses its pointer (§11).
- Profile entries have no `until`; they leave only when replaced or retired.

## 10. Surface size

**No limit, ever (owner, #953).** The surface may grow as far as the model judges it needs.
Growth meets two soft forces, never a wall: trims that compress, and resistance to new entries.

- After each commit, the Core measures the rendered surface. When it exceeds the **trim
  trigger**, it records an internal event, `ppma.surface_oversize` (its `threshold` is the
  trigger it passed).
- That event runs a **trimming pass**: the Core first lets go of what has run its course by rule
  (below, no model), then, if the surface is still over the trigger, a jurisdiction call whose
  question is "compress the surface as much as you can without losing what matters: merge, retire
  or summarise entries, and bring `until` forward where it fits". It aims for half the trigger it
  passed (`TRIM_AIM_SHARE`, #1279), told to every ask as `aim`, and stops earlier rather than lose
  something that matters. The trimming pass uses the same verbs and primitives, so it is recorded
  like any memory change. It runs in the Ingestor, not the Commander: only the Ingestor changes
  entries (ADR-0019 keeps action from changing memory).
- **One ask carries at most a slice** (#953): the surface has no limit, but one trimming ask
  does. A surface within `TRIM_SLICE_TOKENS` (16k, #1148) is shown whole in one `ingest.trim` ask. A
  larger one is cut into slices that each fit: the active entries grouped by category (so merges
  within a category stay possible), whole categories packed into slices in name order, a category
  too large for one slice split by `last_seen`, least recently seen first. Each slice gets its own
  ask (at most `TRIM_CONCURRENCY`, 4, at a time) showing only its entries as the surfaces, told
  which part it is (`SLICE`) and stamped with the labels of what it shows (ADR-0033); the changes
  each answer makes carry the sources of that slice. Every answer is applied to the one working
  copy, in slice order. A slice whose ask fails is noted in the rationale and the others still
  apply; the pass is skipped only when every ask failed and nothing changed.
- **Base threshold:** configurable, default **64k tokens** (owner decision): the first trigger,
  and the unit of the resistance levels. The gate reads a budgeted slice (§6.1, #950) and so do
  jurisdiction, burst, batch and the one-ask intake (§6.2a, §6.3, #1114), the Commander's decide
  ask (§8.2, #1244) and the exit check (§9, #1169): no ask reads the whole surface past a size.
  The base sets where the soft forces start.
- **The trigger moves, with hysteresis** (#953, #1279): each trimming pass whose every ask
  answered records the size it left (`surface/size`, `{"after": tokens, "aim": tokens,
  "complete": true}`), also when it changed nothing. The next trigger is the base or
  `TRIM_HEADROOM` (100%) above what the pass may count as its leftover, whichever is larger; the
  leftover is the size it left, or its `aim` when it missed it. So a pass that reached its aim
  (half the trigger) leaves a trigger twice what it left, and one that could not leaves the
  trigger it ran at (within rounding): the trigger can fall, but does not rise past the one a trim
  passed, so a surface neither the rules nor the model can shrink does not ratchet it up pass
  after pass. A pass that asked the model and missed its aim also records `retry_at` one hour
  ahead, like a failure: it is not trimmed minute after minute. A pass that asked nothing records
  no retry time: the rules did shrink the surface, for free, and throttling them would leave it
  over the trigger with no cheap way back down. **A failure never moves it** (#1148): a pass with a failed
  ask keeps the last
  complete pass's result and records `retry_at`, an hour ahead (`TRIM_RETRY`); no trim runs before
  then, and the next one aims at the same trigger. (Before #1148 a failed pass recorded the size it
  measured, and live the trigger climbed from 64k to 337k in a day of timed-out asks. A record from
  then carries no `complete` mark, so its size is not trusted and the trigger is the base until a
  complete pass.) One trimming pass at a time; each is recorded with the size before and after. A
  trim ask may take 240 s (`TRIM_BUDGET`), twice the default, because its answer is long; the
  whole pass has 240 s too (`TRIM_PASS_SECONDS`), because it runs in the commit's post-entry hooks
  inside the space's ingest lock, where a user's event waits for it. Each ask gets what is left,
  and a slice not asked in time is a failed ask; the record keeps the first such slice
  (`resume_slice`), and the retry asks from it on, wrapping round, so the tail is reached.
- **The Core's own trim** (#835, #953, #1279): before any ask, and again after the asks, the Core
  retires, with no model, every situation whose `until` has passed and that nothing holds: it has
  run its course. When that step leaves the surface at or under the trigger, the pass asks no
  model at all: the rules were enough. That is keyed on the size, not on the rules having changed
  anything (F5): a surface that already loads under the trigger — a stale measurement, one that
  shrank since the trigger fired — is left alone the same way, and the rationale says which.
  When asks do run, they are told the size the
  rule step left, not the size that triggered the pass. It retires nothing still in its time and
  nothing lasting to make the surface fit, never held work (ADR-0039) and never an entry with open
  work on it. The pass records each failed ask and each rule-only reduction in its rationale; it
  is a failure (§15) only when nothing changed.
- **Resistance** (#953): as the surface passes 50% and then 100% of the base, the framings that
  may create entries (jurisdiction, burst, batch, intake) say more firmly to reinforce, update,
  merge or supersede an existing entry, and, at the last level, to give a reason starting "new:"
  for an entry no existing one fits. Above the last level the wording stays the same however
  large the surface grows; adding is never refused. Each proposal records its size, level and
  how many entries it created and changed (basis `size`), so the add/update ratio can be read
  over time (prompts doc §3).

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
| Calibration priors | per command type (suite TOML at startup; not a state record); normal model commands form an effective prior by shrinking raw 0–1 self-rating toward it with `raw_weight ≤ 0.5`; judged outcomes then move that prior using `calibration/labels/` joined with `calibration/issued/` (#821, #865); the raw shrinking needs `min_labels` judged normal-phase labels **of the answering engine version**, so a new S1 model version starts from the configured prior and passes its own recalibration check before its self-rating counts, a draft that names no version never uses it, and only a draft the model decided is stamped with the version (Core-composed notices set their own confidence) (#156, ADR-0006) |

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

The bytes travel once, as the attachment: the `EVENT` and `CHUNK` blocks name an inline `data:`
resource by media type and size (`data:image/jpeg (144525 bytes, attached)`), never its base64
(#370). An ask that shows the block but sends no bytes names the resource `not attached` instead
(§6.3), so no model is told to look at a picture it was not given. **Only the asks that look at
the media carry it** (#601): the gate (§6.1), extract (§6.2), the one intake ask for the user's
own words (§6.2a), batch extract (§6.5) and the Commander, which carries the waking events'
attachments. Jurisdiction (§6.3), the burst ask (§6.3a) and batch jurisdiction (§6.5) read the
records extract wrote, never the raw event, so they carry no attachments; neither does trimming.
An attachment never lengthens an ask's budget (§15). An agent that can see an attached picture is asked, in words that know no domain, to look at
it and say what is in it (`_render.PICTURE_INSTRUCTION`). The app digests a photo into its own
record (a diet app's kcal and items); PPMA records what the picture shows and estimates no numbers
the event does not give. Claude Code reports which attachments it opened (`ModelProvenance.opened`,
from its `stream-json` transcript; a warning names an unopened picture); the OpenAI-compatible
adapter sends pictures as `image_url` parts.

### 13.4 Kept out of the Core

Routing, retries and timeouts, media fetching, answer validation and repair, record/replay, cost
accounting: all behind `ask`. The Core never depends on prompt formats, CLI flags or model names.
This is what keeps the later HyperAgent layer (#162) a swap of `bootstrap` wiring, not a Core change.

The one thing the Core adds to every request is its **sensitivity**: the labels of what informed
it (ADR-0033). The Ingestor stamps the event's labels, plus the surfaces' where a stage shows
them; the Commander and the exit check the entries they show; converse every sensitive label (the
turn is the user's own words); a dispatch its flow's labels, which the mission ask carries.
HyperAgent refuses a request its engine is not cleared for, and the stage records the failure.

## 14. Fixed Core rules

These hold whatever the model answers. They are the guarantee tests (§17).

1. `user.*` events, answers to asks, outcomes of PPMA's commands and mission reports are never noise
   (an outcome may still stay on its work record with no entry, §6.1).
2. A `user.request` reaches the external surface (at least its topic) and gets a user-facing answer.
   The Commander also sees the original request on its wake, with its event sensitivity, so
   extracted preferences cannot replace the action the user asked for.
   When the Commander's answer sends nothing user-facing to the requesting app (a `ui.*` command,
   or an effect tool of that app itself, which shows its own result; a query or a claim does not),
   the Core adds a `ui.notify` "About
   your request" in its own words: that it is looking into it when the decision moved something,
   that it could not act yet when nothing moved. Never the review: that is PPMA's own record of
   why, not an answer (#1008). In the PPMA inbox
   of the owner's space the feed showed the request when it came (#695) and a converse turn
   answered it from the external surface beside its intake (ADR-0040), so there the
   Core adds nothing. The converse turn from `inbox` gets its own framing: answer a question; for
   a request, say what bears on it, never that it is done.
3. An answered ask reaches a Commander wake (#250).
4. `origin` comes from the event's real source; a model cannot claim user or app authority.
5. An app's own record changes only by that app or the user. Read per handle (ADR-0046): the
   claim is the first reporting app's; another app whose handle the entry holds adds evidence
   and changes only its own handle, which only the Core sets. The first app's own changed report
   of an item it holds the handle for updates its own entry (§4) rather than leaving a second
   entry for one item; that app's record alone decides, so a record the app did not attest, or a
   link, keeps the creation as its own entry.
6. Replicas never appear on a surface or reach an outsider.
7. Every decision, command, entry change and plug-in version is recorded with provenance.
8. No raw model confidence is emitted; the confidence step always runs.
9. A command past its deadline is never issued; an unknown tool is recorded, never silently dropped.
10. A plan's pre-approved steps run only while the plan is active.
11. **No model failure crashes PPMA.** A failed or malformed answer is contained in the stage that
    asked, recorded, and PPMA keeps running (§15).
12. **PPMA does not act on a premise its records contradict** (#262, ADR-0032). An entry marked
    `unplaced` (§6.3) may only be told or asked about: a non-`ui.*` command, a dispatch or a
    plan with effect steps bound to it (`about` or `premises`) is withheld as unmet (a `ui.*`
    command may name it in `premises`: that is telling or asking about it); on a wake
    about one, such an effect with no `about` is withheld too; and when no `ui.*` command names
    it on the wake of the commit that marked it, the Core adds a `ui.notify` to the app the
    event came in, once (an unregistered app is recorded as unmet, never replaced by another
    app). A command whose `premises` do not resolve is withheld (§8.2); the id of a
    `user.request` among the waking events resolves (#1695), any other event id does not.
13. **A command never carries a label its target is not cleared for** (ADR-0033). Every entry
    records the `(app, type)` of the events that shaped it (`shaped_by`, never rendered). A
    command's flow is that of the entries it binds (`about`, `premises`, and what they link to)
    and of the entries that woke the decision, plus every answer the Commander saw, or of the
    whole external surface when it binds nothing; a plan keeps its install-time flow and its
    effect steps are checked at install and inside the commit of every fire. A command with a
    `(source app, label)` its target is not cleared for (not its own app, not `general`, not
    pinned `full` by the owner) is withheld as unmet; an undecided pair is recorded as a pending
    flow. The owner's `limited` clearance (ADR-0033 decision 9) reduces instead of withholding:
    a command whose every uncleared pair is `limited` goes out without the arguments that carry
    values. A property of the tool's `input_schema` declaring `x-ppma-carries: time` or `title`
    is kept; a property declaring `value`, or declaring nothing, is dropped — the hint fails
    closed, so an app that says nothing keeps nothing. A kept property is dropped too when its
    text copies content behind a label the target is not cleared for (rule 12): the hint says
    what an argument is for, not that its text is free of values, and a plan step also drops the
    arguments recorded as copied when the plan was installed, since their source entry may have
    left the surface since. A required property that would be dropped holds the whole command, as
    does a command left with no argument at all and any pair that is not `limited`: the reduction
    is all or nothing, and the args actually issued are what the content check (rule 12) and
    `explain` read, at install as at fire. Each reduction is a `flow_reduced` basis ref,
    `<label>/<target>` with a note naming the removed arguments ("removed notes"), recorded only
    once every check passed and the command actually goes out, so what left with the command is
    recorded; a plan step the same rules reduce is reduced when it fires and again inside the
    commit of that fire, and a step held inside its commit carries the `flow_hold` refs, never a
    reduction it did not get.
    A claim or release (a tool tagged `holding`, rule 15) whose args are only the URI of work
    its target app reported is not checked: it carries the app's own information back to it, as
    the Core's own claims do (#791); one with any other arg is checked as usual. The
    copied-content check reads only the rationale of such a claim or release, and every arg of
    any other; for any command it ignores the URIs of work its target app reported and their
    parts (an account handle, a repository), which that app already has (#1764). Each held label is also a `flow_hold` basis ref (`<label>/<target>`, the owner's answer
    `ask` or `deny`), so how often the policy blocks is counted (`/_local/status.flow`, the
    soak), a `limited` hold among them. When the owner pins a pair to `full` that PPMA held
    commands for (pending, `deny` before, or `limited` before — work that had to be withheld
    whole because it could not be reduced), the same decision commits a wake record of kind
    `flow_cleared` whose text names the pair and the answer it replaces, so the Commander decides
    again on what it held (#437); `deny` and `ask` never wake. Setting a pair to the level it
    already has wakes nothing.
    `ask` starts a pair over: a hold under `deny` leaves no pending record, so after `deny` →
    `ask` → `full` the held work is decided again on the next wake, as before #437.
14. **The user's words are said once, and a question is disposable** (#691). A question or a
    one-off ask is not a standing instruction: its rule 2 episode (`User asked: …`) is retired by
    the Core in the commit of the Commander decision on the wake its intake left (`answered by
    decision <id>`), unless a plan of that decision is bound to it or later words reinforced it;
    a failed ask leaves it to its `until`. A new entry a `user.*` event made that `contradicts`
    an entry PPMA held supersedes it (retired, `replaced_by` the new one), unless the held entry
    is an app's own record or a lasting entry the new situation would end. Two new entries one
    `user.*` event made whose claims restate each other (content words, filler such as "the
    user told PPMA" left out) become one: the lasting one, else the first, is kept. The
    jurisdiction framing for the user's words says the same (prompts doc §3).
    A `ui.*` command to an app the waking event came in is not checked (ADR-0033 Amendment 1).
15. **PPMA does not do work someone else holds** (ADR-0039, #733). An `app.holder` report is
    intake with no model call: it finds or creates the source app's `commitment` whose `work`
    URI it names (origin `app`; the `work` hint identifies alone) and sets its holder record
    (`Entry.hold`: holder, strength, who, offered, until, the report's id, the Core's
    `held_since` keyed on `(holder, who, strength)`, the hand-over, PPMA's claim and released
    claims); `closed` retires it. Only the Core or the entry's own app sets a holder
    (`set_holder`, no verb names it), so no model answer can. A held commitment changes only by
    its own app (primitives rule 9, #792): the user's words, another app and the Core actor may
    add evidence and links, never supersede, replace, retire it or move its tier or `until`,
    no new entry may name its `work` (a `contradict` is dropped), and an `observe` naming
    it reinforces it, so the work keeps one entry and its
    holder. Words that hand work back reach the Commander, which releases. A report whose `causation_id`
    names PPMA's claim in force, or any claim command still in flight for the work, reads as `ppma`;
    a released claim's does not. In the Commander
    (`commander/holding.py`), a command, dispatch or plan effect step bound to a held commitment
    (`about`, `premises`, or its `work` URI in args, goal or context) is checked: `ppma` passes;
    `user` hard and `other` hard are withheld with the holder named; `user` soft is withheld and
    asked once (`ui.ask`, a yes is a hand-over); `other` soft, `none` and `unknown` pass through
    a claim when the app's `take_open` allows it (teammate, the default; the owner pins it per
    app on `/v0/spaces/{space}/holding/{app}`) or after a hand-over. A hand-over (`offered`, a
    `user.request` naming the work's URI or title, a yes) ends on a newer hard hold PPMA did not
    cause, a close or a release; `other` hard ignores it. Through a claim: the Core issues the
    app's `holding: claim` tool (`{work}`) and withholds the effect until the outcome, which
    wakes the Commander; `executed` (or `modified`) makes PPMA the holder, `rejected`/`expired`/
    `dismissed` leaves the work unstarted until the app reports again, and `failed` — the app could
    not say what it wrote — is not a loss: the attempt may still be in force, so it is kept, the
    work is claimed again once `CLAIM_RETRY` (15 minutes) has passed, and a later report it caused
    names the claim that won (ADR-0039 Amendment 2). An app with no claim tool gets an internal claim
    and the user is told. A dispatch on held work that ends other than `completed` releases it
    (the app's `holding: release` tool, else the user is told once); so does a won claim no
    work uses: on the wake its outcome caused, when the decision binds no command (a `ui.*` or
    query included; a claim or release is not a use), dispatch or plan (whatever its steps) to
    the work, issued or withheld, and no other open work or active plan hangs on it,
    the Core releases it (#792; the held effect is not kept to start by itself, the outcome
    wake decides). A release only ever ends PPMA's own hold. A plan's effect step is checked again when it fires, and held unless PPMA
    holds the work then (firing can neither claim nor ask). A work URI binds only itself, never
    a longer URI it prefixes. The Core's ask or notice goes to the PPMA inbox in the owner's
    space, else to the work's app only if that app shows it. Claims, releases, `ui.*`
    and queries are never checked; a hold is a `holder_hold` basis ref, never a notice. Work
    that binds no held commitment (PPMA's own checks, lookups, summaries) is not checked.
16. **A plan follows what it is about, and a dated commitment the user gave is kept** (#909).
    Before each decide the Core checks the entries the wake names (plus the `about` entries of
    active plans that name them) against the plans: a **stale** gap is an active plan with a
    next step to come while an entry of its `about` is missing or retired, or changed after the
    plan was last set, or ending (`until`) before the plan's next step; an **uncovered** gap is
    a commitment the user stated, still ahead, that no active plan and no open non-`ui.*`
    command keeps (an open question does not count). The due gaps' lines reach the model as
    `WOKE_BY.must_answer`, and each (entry version, plan version) is shown to at most two
    decisions — the wake that found it and one `plan_check` wake — after which it is recorded
    as an unmet `plan_check.` basis ref and dropped. A marker per gap
    (`surface/plan_check/<stale:plan:entry | uncovered:entry>`) keys the matter on the entry's
    `last_changed` and the plan's version, so a change on either side makes it due again, and a
    failed ask writes no marker. A decision that installs or amends a plan past its entry's
    `until` creates the gap itself and gets the same one `plan_check` wake.
17. **PPMA does not ask a question whose answer it cannot act on** (#1046). A `ui.ask` that
    repeats one the user answered (nearly the same question, or nearly the same on an entry that
    ask served) is withheld as unmet when, within the last 14 days, a command (not a `ui.*`) or
    dispatch bound
    to an entry that ask served came back `failed` or `rejected` (a dispatch: every outcome but
    `completed`) after the ask was answered, and no newer successful outcome of the same tool
    (the same command, or a completed mission after a failed one) served one of the same
    entries: something has to change before the question is worth asking again. The decide
    framing asks the model to judge this itself first, with `RECENT_FAILURES` as evidence
    (prompts doc §5); this rule is the Core's backstop, recorded like any held-back ask. Neither
    it nor the asked-before check applies to a Core-composed ask (rule 15's, tracked per hold). The
    same framing writes every `ui.ask` and `ui.notify` text in plain words for the user (#1048):
    no internal code names, ids, entry wording or project jargon, and an issue or item is named
    by what it is (repository and title), never by a number or a nickname alone.
18. **A correction that names its statement does what it says** (#1032,
    `core/ingestor/corrections.py`). A `user.correction` with `statement_id` (an active entry)
    and `action` is applied by the Core after the model's verbs, whatever they were, and when
    the model failed for good too: `replace` and `wrong` retire the entry, `replaced_by` a user
    entry the rule itself creates, holding exactly the correction's text (confidence 1, same
    category and tier; `wrong` also links it `contradicts` the old one). Whatever the model made
    from the same event with that text, or put in the statement's place, is retired into it. A corrected situation keeps its `until` only if it is at least `CORRECTED_TTL`
    (7 days) away. `forget` retires the entry with nothing in its place, and every entry the
    model made from the forget itself. An app's own record is never retired by this rule (rule
    10 of the primitives, ADR-0025 Amendment 1): `replace` and `wrong` put the user's entry
    beside it, linked `contradicts`, and `forget` puts a user entry "The user asked PPMA not to
    rely on this: …" beside it, linked the same way; the newer user entry prevails, so the record
    is marked `challenged` (#1143) while the app itself is unchanged. The user's active entries
    against the record from earlier events give way to the new one (retired "corrected by the
    user", `replaced_by` it, their challenges taken over), so one user entry stands beside the
    record, the newest (#1205). Rule 5's user half then
    keeps every later app event and the Core's own passes from changing the user's entry. A
    correction naming a statement an earlier correction already replaced (retired "corrected by
    the user", `replaced_by` the user entry this rule made, or superseded by the model's
    stand-in this rule then retired into its entry) applies to that replacement instead,
    following the chain to its end (#1144): a second Edit or a *Forget this* sent before the
    first correction committed, or after it, acts on the user's newest statement. No other
    `replaced_by` is followed. A correction with no `action` (or an
    unknown one) stays plain user input; a statement that is not an active entry, or is held
    work (rule 15), is left alone with the reason on the rationale.
19. **An app's changed report takes back what the user said against it** (#1143,
    `core/ingestor/prevailing.py`). When an app states its record anew (a changed claim, or a
    new record that replaced it) after a user's entry that contradicts it was stated, that user
    entry is retired, `replaced_by` the record ("its app reported a change since"). An app
    restating the record unchanged adds evidence only, so the user's correction keeps
    prevailing; another app, the user and the Core never take it back this way.
20. **A record an app reported always lands** (#1318, `core/ingestor/applying.py`). When every
    application that binds an app event's record is dropped (an entry id that does not exist, a
    failed precondition, a bad argument), the Core observes the record as its own entry, as that
    app: its origin, `data` and confidence follow rule 4, and the rationale names it
    ("rule 20: kept <app>'s record after dropped <verb>"). A verb nobody registers binds by its
    `record` argument. A situation keeps the dropped application's tier and `until` when they
    are usable, else it gets an `until` three days on, so it reaches the exit check like any
    other. Held work (rule 15) keeps its one entry: the record reinforces it. A record no
    application bound was left out by the model's judgment and stays out. A model's mistake may
    cost a merge or a link, never the app's facts. Before it observes, rule 20 looks for the entry holding the app's handle, else one of the
    same identity, and reinforces it (ADR-0046 point 4, §4), so the item keeps one entry with
    both apps' handles where either matches.
21. **Health copy the user reads names no condition and suggests a doctor** (#1113,
    `core/flow/health.py`). A `ui.notify`, `ui.deliver_brief` or `ui.ask` is health copy when its
    `about` or `premises` bind an entry that *declares* the `health` label — the owner's label
    for its type, or its manifest's `sensitivity`; a source nothing declares fails closed for
    rule 13 but is not known health copy, so an ordinary notice about it is left alone. A
    `premises` naming work rather than an entry is read as that record's own `about`, as rule 13
    reads it, and a text that copies a surface entry is about it too, as rule 13's flow reads a
    copied fact: a notice that leaves `about` empty and repeats a health entry's words is still
    checked. Naming a piece of work by its URI, or a part of it (an account handle), copies
    nothing when the target or an entry the notice is about reported that work (#1764). The
    check
    reads the text the user would read: a notify's title and body, a brief's title,
    `body_markdown` and the titles of its `resources`, an ask's question and options. Text that
    names a condition (`arrhythmia`, `fibrillation`, `atrial`, `afib` — spelled apart or
    hyphenated too, "A-fib" — and their Chinese names, Simplified and Traditional) or
    a diagnosis (`diagnose`, `diagnosed`, `diagnosis`, `diagnosing`, `诊断`/`診斷` — whole words,
    so an ordinary "diagnostics" is not one), or that suggests no care (no doctor, physician,
    clinician, hospital, emergency or urgent care, and no ambulance or A&E, no "the ER", and no
    emergency number as *advice* — "call 911", "dial 999", "phone 112", the number directly after
    the verb; "can reach 112 bpm" is a reading, not advice — in English or Chinese, every Chinese
    care word in both scripts: a doctor, a physician, a hospital, urgent care, an ambulance), is
    withheld as unmet
    ("withheld by core rule 21: health copy names a condition or diagnosis" / "… does not suggest
    a doctor"). A plan's effect step is checked when it fires and again as the step is committed
    (`facade/timers.py`), so a label or manifest that changes in between cannot let it through:
    its text is the model's too, written when the plan was installed, and a `ui.*` step is
    withheld the same way when the plan binds such an entry *or* the flow the decision that
    installed it carried (`Plan.flow_sources` — the wake, the answers, the copied entries), so a
    plan installed on a health wake that binds no entry is health copy too — the plan stays, and
    the step issues nothing. It reads the model's own words: the past answers the Commander offers
    as ask options are the user's, and the Core's own notices are never checked. A converse reply
    cannot be withheld: when it names a condition, or when it copies a declared-health entry and
    breaks the rule, the Core asks once more with the rule restated (§15's shape re-ask), and
    when that reply fails too it answers in its own words, in the turn's language (English,
    PPMA's default, and Simplified or Traditional Chinese)
    ("I can't make a medical judgement from what PPMA holds. Please talk to a doctor about
    this.") with a `failure` basis ref; the dropped text is never recorded. A reply that copies
    a declared-health entry and gets the rule right goes out as it is. The copy index and the
    labels are read only for a reply that may be health copy, so an ordinary turn pays nothing
    extra; when the labels cannot be read, a reply that copies and suggests no doctor is kept
    back as if it were health copy, so a state miss cannot let one out.
22. **A mission's effects act only on what the user's answer named** (#111,
    `core/commander/assemble.py`). A dispatch decided on a wake that brought an answered
    `ui.ask` records that answer on its work (`WorkRecord.answers_to`) and in its basis (an
    `answer` ref, "the user's answer to it authorizes this mission"), so `explain` shows what
    the mission answers to. What the answer authorizes is read from the user's side only: the
    active entries the answer's own words name, and the option the user picked. When the answer
    names no entry at all ("Yes, PPMA takes it"), what it consents to is the question the user
    read, so the entries that question text names are authorized too — unless the answer refuses:
    "No" to "Should I email Jordan?" names nobody, and a name the answer refuses even as it agrees
    ("Yes, but not Jordan") is no consent. Neither the dispatch's own
    `about`, written by the model with the plan, nor the ask's, a field the user never sees, is
    authority: a recipient put there is still one the user never named. A decision woken by an
    answered `ui.ask`, or one taken while a dispatch with `answers_to` is still on record (open
    or answered), may not act beyond the answer of the mission it serves: the dispatch whose work
    woke the decision, else the answer whose subject (what its question was about, or what the
    user named) touches the effect's `about`; an effect no answer attributes is held to every
    answer the wake carries and may name only what all of them named, so binding `about` away
    from the mission it serves is no escape either, and two missions' answers arriving on one
    wake do not merge into one consent. A
    value in an effect's arguments that names a *different* active entry of the space — a
    recipient the user never named — is withheld as unmet ("withheld by core rule 22: … which
    the user's answer to ask … never named"), on the mission's report wake, on any wake while its
    work is still on record, and for an effect that names no entry at all, so a widening cannot
    be moved one wake away, put in an effect with an empty `about`, or installed in a plan before
    the report. A value in an identity argument (`to`, `recipient`, per the tool's schema) may
    name an entry by its claim as well as by its id or handle, since a tool writing to someone
    often takes the name; a value that names one active entry exactly is read as that entry
    alone, so "Alex" does not reach an "Alexandra", while a capitalized word that names no entry
    itself may be the start of one. A plan with such a step is not installed, and
    the reason names the step and the ask of the mission the step serves. A refusal word in the
    answer ("not", "instead of", "rather than", "didn't mean") governs the words just after it,
    an option the user did not pick authorizes nothing, and a period ends a clause only where it
    ends a sentence, so an address ("alex@example.com") stays one word. A value no entry places
    is left alone, as rule 12 leaves an unplaced premise, and a dispatch woken by anything else
    (a request, an app's event) grants nothing: its effects are checked as they always were.

## 15. Concurrency, ordering, failures

- The ingest lock covers what must not interleave: jurisdiction, every commit, the post-entry
  hooks, outcomes, continuations, resumes, import closes and command-expiry timers. Since #859
  it no longer covers a plain app event's gate and extract, which run before it (§6.3a): up to
  as many app events as the background lane has workers prepare at once, while the lock still
  hands jurisdiction and commits one at a time per space, in ledger order, urgent work first.
- The Commander reads a surface version. It commits unless an entry it relied on (its `about`
  and the entries its review cited) or an open work record it saw changed meanwhile. Any change to
  the surface is not enough to discard it. Otherwise it reruns on the newer version. A notice or
  brief (`ui.notify`, `ui.deliver_brief`) it saw open and that the app reported `executed` on its
  own with no result or detail meanwhile (§6.1) does not count: that answer says only that it was
  shown, and creates no separate `answer` wake (#721). Its answered work remains in `OPEN_WORK`
  until the next substantive wake lets the Commander see and settle it (§8.2); a decision already
  made while it was open is still valid (#834).
- One Commander wake at a time per space. Triggers arriving during a wake are coalesced into the
  next one.
- **An answer that breaks its schema is re-asked once**, with the validation error. If the second
  answer also fails, the failure is logged and recorded (`ppma.trigger_failed` plus a NOOP
  decision readable by `explain`), and processing continues with the next event, chunk or wake.
  An answer cut off at the ask's output budget (`AskBudget.max_tokens`, #688) is re-asked the
  same way, asking for a shorter answer; a second cut-off fails like any broken shape.
- **Transport failures** (timeouts, dropped connections) are retried by the lane with backoff, as
  today (#109, #200); once retries are exhausted they are recorded the same way.
  **Amended by ADR-0028 §6 (accepted 2026-10-16):** once HyperAgent's call policy (#157) exists,
  one engine call is retried there, bounded by its deadline and `AskBudget`; adapters stop
  retrying on their own, and the lane keeps a trigger-level retry with two attempts for live
  agents, only for outages longer than one call's budget.
  *Done 2026-10-17 (#331, part of #157):* `CallPolicyAgent` retries a transient failure of one
  call up to five attempts (waits of 2, 4, 8, 16 s), bounded by the ask's one wall bound — its
  deadline, else `AskBudget.max_seconds` (the next bullet); `LLMClient` no longer retries;
  `LLM_LANE_RETRY` is two attempts, 60 s apart.
- **One wall bound per ask, not per event** (#601). An ask has one wall bound: its `deadline`
  when it has one, else its `AskBudget.max_seconds`. An ask that names none takes the deployment's
  default — 120 s, or the longer limit `--agent-timeout` configures (#564) — and a task that needs
  its own bound, such as a dispatch's envelope, sets it and keeps it. Every attempt gets
  `min(max_seconds, what remains)`, so retries, backoff and a shape re-ask spend from that bound
  and never multiply it (ADR-0028 §6). A deadline may exceed the default — a dispatch's does — and
  then `max_seconds` caps one attempt, not the ask. A request that sets only a deadline keeps the
  deployment default per attempt; the mission and dispatch path sets `max_seconds` from its
  envelope's wall budget, so it is not cut at the default. `PPMA_LLM_TIMEOUT` is the transport
  timeout, not this bound. Running out raises `BudgetExhaustedError`, which is
  permanent, so the lane's two attempts 60 s apart (`LLM_LANE_RETRY`) are for an engine that is
  unavailable (`EngineUnavailableError`, an outage that outlasts one call's budget), never for a
  spent budget. What adds up is the number of asks: a photo's gate, each extract pass (one or two when
  extract names additional categories), and jurisdiction are each bounded separately (a user's
  own words are one `ingest.intake` ask), and the Commander's asks follow. The bound covers one ask, not the wait a user sees for one meal;
  `Profile.latency_budget_s` is not applied to asks today. An attachment never lengthens the
  bound, and the asks that do not read the media carry none (§13.3). *Decided 2026-10-22
  (#601): the rules stand as written; the 120 s timeout and the attachment boundary are
  intentional, and a live re-run decides whether any stage needs a tighter budget.*
- No failure inside one stage, event, chunk or wake may stop the lanes, the scheduler or the server.
- **Cost:** each decision records its calls and tokens in its basis (#225).

## 16. What changes outside the Core

- **North contract:** additive only. The `import.*` namespace and its three types, plus
  `ppma.import_progress` / `ppma.import_finished` (§6.6). Reserving `import` means no app may use
  it as its id; no app does today. `about_me` statements render the external surface.
  "Why?" (`explain`) gains readable summaries from the skeleton (additive, #255).
  `user.correction` keeps its shape and becomes plain user input; it gains an optional
  `action` (`replace | wrong | forget`, #1032) that makes a correction naming its statement a
  Core rule (§14 rule 18).
- **`/_demo/*`** (demo-only, outside the contract): the routes keep their current shapes, filled
  from v0. Situations fill the places hubs had, and fields with no v0 meaning stay empty. The
  "PPMA Live" panel (`tools/live-panel`) keeps working with no suite change. It is replaced later
  by an app interface for the Core. *(2026-10-17: the demo profile is gone; the ledger and status
  shapes live on at `/_local/ledger` and `/_local/status`, ADR-0031.)*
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

## 18a. Implementation (2026-10-16, PPMA#281)

v0 is implemented on `feat/core-v0` (PR #291) as this spec describes, with the layout of §18 and
a facade `core/v0/` the Runtime holds behind a `Core` Protocol. The implementation plan,
`docs/plans/2026-10-16-core-v0-implementation.md`, is the record of the shared types, state keys
and seams; its §12 lists every deviation from this spec with its reason. The ones that change what
an app or a reader of this spec would expect:

1. Extract records carry `asserted` (prompts doc §2): the Core cannot tell an app's own record
   from content it carries, so extract says which; `origin: app` is still granted only for the
   source app's own event, and the user's events are always `user`.
2. The Core itself may retire a situation and move its `until` (let go, keep, trim) whatever the
   entry's origin; an app's or the user's claim and confidence stay theirs (§7.1 is kept for
   those). User-stated entries are protected like app-stated ones.
3. Import membership is a ledger range: an app event recorded between `import.started` and the
   session's close belongs to it, as well as one carrying the `import_id`. The demo apps load
   history through their simulation routes and stay unchanged (§6.6), so they stamp no
   correlation id; the `megaentrance` app opens and closes the session.
4. A dispatch's budget derives from the `deadline` the prompts doc names (§8.2 names `budget`).
5. The `Harness` port stays as the Runtime ↔ Missions seam; v0 implements it over `ask`.
6. Surface size is estimated as `ceil(characters / 4)` tokens.
7. Command expiries are committed timers under v0, so a restart cannot leave open work pending.
8. Per-category extract calls (§6.2) are not implemented; multi-modal events route by media class.

## 19. Still open

1. **Prompts** are drafted in [`epistemic-core-v0-prompts.md`](epistemic-core-v0-prompts.md).
   They are the Core's task framing and answer shapes, independent of any agent; they will change
   with the first live runs.
2. **Import contract change:** the `import.*` models, `docs/contract.md`, a CHANGELOG entry and
   conformance tests come with the implementing PR (AGENTS.md §6). A file upload route for the
   PPMA app comes later.
