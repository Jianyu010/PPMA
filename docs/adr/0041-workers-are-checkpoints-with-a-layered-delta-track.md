# ADR-0041: Workers are checkpoints with a layered delta track, not live sessions

- Status: Proposed
- Date: 2026-10-19
- Issues: #786 (this ADR), #677 (history vs fresh sessions, phase 1 E), #784 (session vs fresh vs
  handoff note), #785 (routing), #782 and #783 (the Core's asks), #170 and #171 (long-lived
  missions, mission state across restarts)
- Related: ADR-0026 (one `handle`, every model question through `ask`), ADR-0029 (Missions),
  ADR-0033 (flow policy, rule 13), ADR-0039 (work URIs and holders)

## Context

#786 asked how PPMA could reuse agent sessions safely: a Worker owning a live session, a
partition key it never crosses, a committed surface delta since its watermark, and reset rules.
Two experiments answered the prior question, whether a live session is worth keeping at all.

**#784** (GLM-5.3 through opencode, 5 lanes, follow-ups at four relevance grades, 130 runs, success
checked by code). Input cost against a fresh session (miss + 0.1 × hit):

| follow-up is in the | resumed session | fresh + handoff note (≤ 200 words) |
|---|---:|---:|
| same task | 0.51 | **0.44** |
| same project | **0.67** | 0.85 |
| same domain | 1.18 | 1.24 |
| unrelated | 1.45 | 1.16 |

Success was at the ceiling (118 of 120, no difference between arms), so this is about cost and
latency. A session pays off only inside one piece of work, a short note gets most of that, and a
misrouted session costs 1.2–1.45× fresh.

**#785** (the owner's real ledger, 1,511 ingested events, local models only, PR #864). 83% of real
events start new work. Skeleton links are precise when they fire (58 of 60 unique links right)
but reach only 34% of follow-ups; similarity routers reach more and misroute 6–8%. A summary
frozen at a lane's start decays to 0 recall as the lane grows; a rolling one does not. The only
reliable router is the exact ID the app reports.

A live session also carries the whole isolation burden #786 listed: partition, sync, invalidation
on trust or model change, all over opaque engine state that PPMA cannot inspect. A note is data:
committed, inspectable, flow-checked like any other content. The owner's direction (2026-10-19,
on #786) is therefore checkpoints, not sessions, plus a delta track that keeps each checkpoint's
view of memory current.

**Cache facts** (csi gateway, GLM-5.3, measured 2026-10-19). The prefix cache is keyed by content,
not by session: `user` and `prompt_cache_key` change nothing. It matches whole messages from the
start of the request and stops at the first message that differs. Text appended inside a message
never hits. A changed second message keeps the hit for the first. **Lifetime:** a 26k-token
prefix still hit (25,920 of 25,950 cached) after 120 s, 300 s and 600 s idle; each probe reused
it, so a prefix lasts at least 10 minutes after its last use, and the upper limit is not measured.

Alternatives considered: live sessions per work item (rejected by #784's numbers and the isolation
cost); one rolling session per space or per domain (the "same domain" and "unrelated" rows);
similarity routing as the primary router (#785's misroutes); a frozen summary per lane (#785's
drift).

## Decision

### 1. A Worker is a checkpoint: pure data, one per work ID

A **Worker** is a record, not a process or a session. No engine state outlives a mission. Each
mission starts fresh; what carries over is the Worker's data.

Its **key** is the exact ID of one piece of work, in this order:

1. the work URI an app reports (ADR-0039: `code://github/<owner>/<repo>/issues/<n>`, a mail
   thread, a calendar event). Folding a PR or a `<n>-…` branch into its issue is the app's or
   connector's knowledge, reported as the PR's work URI; PPMA does not guess it;
2. a goal or commitment entry the dispatch is bound to (`entry:<id>`).

The **number of Workers is dynamic**: one exists for each work ID that has had a mission and has
not been retired or archived (points 6–8).

A Worker's **state**:

| Field | Meaning |
|---|---|
| `key` | the work ID above |
| `partition` | space, clearance and sensitivity labels, engine and model, tool scope, trust generation (point 3) |
| `note` | the handoff note the last mission wrote, at most about 200 words, with its sources and labels |
| `verdict` | the Core's review of the last mission's proposals: accepted, modified, rejected, and why |
| `watermark` | the delta sequence number the last mission's context was rendered at (point 2) |
| `status` | `idle`, `running`, `pending` (inputs wait behind a running mission), `retired`, `archived` |
| `pending` | ledger event ids of inputs that arrived while a mission ran |
| `last_input_at`, `missions` | for the idle timer, capacity and observability |

**Worker records are Core state** (ADR-0029 point 1: the Core owns mission records). They live
under `workers/` in the space's state, are written only through `core.commit` (invariant 3), and
are on no surface: no model reads another Worker's note.

**The note is a proposal.** The mission writes it as part of its result (`DispatchResult` gains
`handoff_note`, under ADR-0028 decision 2; the `mission.run` framing asks for it). The Core's
review commits it into the Worker with the review's verdict, truncated to the word cap. The note
inherits the sources and sensitivity labels of everything that mission was given (copied-content
provenance, #448). A note never says a proposal took effect: the next context always carries the
verdict right after the note, so a rejection, a modification or a calibration reaches the next
mission as a fact, never the mission's own claim (#786's "never its own proposals as committed").

### 2. The layered delta track

Every commit that changes the space's surfaces appends one **delta** to the space's track:
append-only, ordered by a space-wide sequence number, keyed to the trigger whose commit made it.
A delta holds only **committed** surface changes (entries added, changed, superseded or retired,
with their rendering), never proposals. The Committer writes it in the same transaction as the
change it describes, so the track and the state cannot disagree.

A delta is **rendered once, at commit, and stored verbatim**, with its labels. Its bytes never
change afterwards, which is what lets it hit a content-keyed cache (point 9).

**A new input for a Worker gets** its checkpoint (note and verdict) plus **every delta after its
watermark**, each delta its own message, filtered by rule 13 for the Worker's partition (point 3).
Several deltas may land between two inputs; all of them go. When the mission starts, the Core
records the sequence number it rendered up to; when the Core reviews the result, that number
becomes the new watermark. Deltas committed while the mission ran are therefore sent next time.

**Pruning.** A delta is deleted once every live Worker's watermark is past it: when the oldest
live Worker is younger than the delta. Retired and archived Workers hold nothing back. Because an
idle Worker is archived after the idle timeout (point 7), no delta outlives that timeout by much.

**A Worker that falls too far behind** gets a **snapshot** instead: the partition's external
surface rendered now, its note and verdict, and its watermark reset to the current sequence
number. "Too far" is either of: the deltas after its watermark are larger than a snapshot would
be (in tokens), or one of them was pruned (a Worker revived from the archive, point 7). The
snapshot is an ordinary surface rendering, so it needs no new memory rule.

### 3. The partition key

A Worker never crosses its partition: space, clearance and sensitivity labels, engine and model,
tool scope, trust generation. The partition is fixed when the Worker's first mission starts.
Rule 13 runs **per ask, every time**: the note, the verdict and every delta are checked against
the engine the mission runs on now, never against the clearance in force when they were written.
A delta whose labels the partition is not cleared for is withheld, not summarised.

### 4. Creation and routing

Routing is deterministic Core code (ADR-0029 point 4: the Core keeps the routing rules); no model
is asked. When the Commander decides a DISPATCH:

1. **Exact app ID.** The dispatch's bound work (its `work` URI, its commitment's `(app, work)`
   identity, a goal entry in `about` or `sources`) names a key. A live Worker with that key and the
   same partition is used.
2. **A unique skeleton link.** Otherwise, if the waking event's skeleton links reach exactly one
   live Worker's work, that Worker is used. Links that reach two or more Workers are a conflict:
   fresh.
3. **Fresh.** Otherwise the mission starts fresh. If the dispatch names a work ID, a new Worker is
   created for it with that mission; with no work ID it is a one-shot mission and leaves no
   Worker (nothing would key it).

Similarity routing (#785's rolling-summary match) is not built. If it is added later, it may only
suggest a Worker, shown to the Commander as a candidate, never route on its own; a summary frozen
at a Worker's start is never used.

### 5. Concurrency: one mission per Worker

A Worker runs **at most one mission at a time**; sequencing is strict **per Worker**, not per
space or per lane. The Runtime's lanes stay as they are: the `dispatches` lane is still the pool
that runs missions for many Workers at once, and nothing about the `interactive` or `background`
lanes changes.

Serialisation uses the Core's existing optimistic validation on the Worker record. A DISPATCH for
a Worker that is `running` or `pending` does not start a second mission: the Core commits the
input onto the Worker's `pending` list and status `pending`. When the Core reviews the running
mission's result, it commits the note and watermark and, if inputs are pending, starts one next
mission with all of them (coalesced, in ledger order) on top of the fresh checkpoint and deltas.
Two decisions racing for one Worker conflict on its record version; the loser re-reads and
becomes pending. Once #170 adds the mailbox (ADR-0029 point 5), a running mission may instead be
sent an input directly; until then, pending inputs wait.

### 6. Retirement: the work closes

Retirement is **event-driven**, the commit of the event that closes the work:

- the app reports the work closed (`app.holder` with `closed: true`, ADR-0039; an issue closed or a
  PR merged);
- the commitment or goal entry the Worker is keyed by is retired or reached;
- a mail thread the app reports as resolved or archived.

On retirement the Worker becomes `retired`, its checkpoint is written into the skeleton as a
`worker` node linked to the work's entry and to its missions (explain and export can read it; no
model does), and the live record is deleted. A pending input on a retiring Worker is handed back
to the Commander as an ordinary wake; it starts fresh if anything.

Work whose app never reports a close (many mail threads) is ended by the idle timeout.

### 7. Idle timeout and the archive

A Worker with no input for the **idle timeout** (default 7 days, configurable) is archived: same
skeleton node as point 6, live record deleted, so it stops holding deltas back. The timeout is a
committed timer intent, so the scheduler reconciles it after a restart like any other timer.

A new input with an archived Worker's key **revives** it: its note and verdict come back from the
skeleton, it gets a snapshot (point 2), and its note is dropped instead if the skeleton shows a
supersede of any of the note's sources since it was archived.

### 8. Reset triggers and the capacity cap

A **reset** keeps the Worker's key and drops its note: the next mission starts fresh on a snapshot.
A reset is triggered by:

- **staleness:** a delta supersedes or retires an entry among the note's sources;
- **a trust or model change:** the engine the mission would run on differs from the partition's
  (a different model, a roster that picked another engine, #855), or the engine's trust generation
  changed. The Worker is re-partitioned. Whether the note survives a model change is rule 13's
  call on its labels; a trust generation change always drops it;
- **topic drift:** the mission reports the note did not apply (`handoff_applied: false` in its
  result), or the Core rejects two missions in a row on the Worker.

A **capacity cap** bounds live Workers per space (default 256). Over the cap, Workers are archived
in this order: the longest idle first (by `last_input_at`), then the fewest missions. A `running`
or `pending` Worker is never evicted.

### 9. Prompt layout: stable and shared first, one delta per message

Because the cache matches whole messages from the start and stops at the first difference, a
mission's request is laid out stable-first:

1. the `mission.run` framing and tool definitions (identical for every mission on that engine);
2. the snapshot, when one is sent;
3. the note and verdict;
4. one message per delta, in sequence order, rendered verbatim (point 2);
5. the input or inputs and `NOW`, last.

A delta is never merged into a previous message, and nothing is appended inside an earlier
message. Whether deltas should instead be sent from a partition-wide base shared by many Workers
(more tokens, but a longer shared prefix) rather than from each Worker's own watermark is decided
by the layered-delta cost results: _placeholder, measured on #786_.

### 10. Restart

Everything here is data: Worker records, pending inputs, the delta track and the idle timers are
committed state, so a restart keeps all of it. A mission cut off by the restart resumes as
ADR-0029 point 1 and #171 already say; its Worker stays `running` until the Core reviews that
result, then starts the pending inputs.

### 11. Observability

`/_local/status` gains a `workers` block per space: counts by status (idle, running, pending),
pending inputs, retired and archived today, resets by reason (staleness, model, trust, drift),
snapshot fallbacks, routing by rule (app ID, skeleton link, fresh, conflict), the delta track's
length and size, and the age of the oldest live watermark.

### 12. Scope and invariants

- **Missions first.** Workers apply to `mission.run` only. The Core's asks (`ingest.*`,
  `command.*`, `converse.reply`) stay fresh, single-turn asks; they get the stable-first ordering
  of #783 and nothing else, unless #782 and #783's data argue for more in a new ADR.
- **Extract stays surface-free:** no delta or note ever enters `ingest.extract`.
- The Epistemic Core is the sole commit authority (Worker records and deltas are written by
  `core.commit`); a Worker's mission still only proposes (invariant 4: `ppma.missions` reads no
  memory, it receives the rendered checkpoint as envelope context); rule 13 applies per ask.
- A live `--resume` of an engine session is out of scope. If it is ever wanted, it is an
  optimisation inside one Worker (same key and partition, a short window, no delta touching what
  it saw), measured before it is a default, in an amendment to this ADR.
- No north contract change: Workers, notes and deltas are internal.

## Consequences

- Easier: no engine state to isolate, invalidate or resume; a checkpoint can be read, exported and
  explained like any record; routing never asks a model; a restart loses nothing.
- Harder: every surface commit also writes a delta, and the track needs pruning; missions must
  write a note and a `handoff_applied` flag, and the `mission.run` framing must ask for both;
  dispatches on one work item now queue behind each other.
- Built in this order: the delta track in `core.commit` with pruning; Worker records, routing and
  per-Worker serialisation (`core/workers/`, the Runtime's dispatch runner reading them);
  `DispatchResult.handoff_note` and `handoff_applied`; retirement, idle timer, archive and cap;
  `/_local/status`. Each step is its own issue under #677 phase 2.
- `ARCHITECTURE.md` (§2.3, §3 Missions) is updated when the first step lands, not by this
  proposal.
- Open, to settle with data: the cache lifetime beyond 10 minutes and the layered-delta layout
  (point 9); the idle timeout and capacity defaults (one user, three days of data so far);
  whether a snapshot should be scoped to the work's linked entries rather than the whole external
  surface; how mail reports a resolved thread; whether the dispatch roster (#855) should prefer a
  Worker's engine to avoid model resets.
