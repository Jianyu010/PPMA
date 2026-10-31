# ADR-0041: Workers are checkpoints with a layered delta track, not live sessions

- Status: Accepted (owner, 2026-10-20; built under #910)
- Date: 2026-10-19; defaults measured 2026-10-20 (#786)
- Issues: #786 (this ADR), #677 (history vs fresh sessions, phase 1 E), #784 (session vs fresh vs
  handoff note), #785 (routing), PR #871 (the #784 harness, with the layered-delta and cache
  runs), #782 and #783 (the Core's asks), #170 and #171 (long-lived missions, mission state
  across restarts), #855 (the dispatch roster)
- Related: ADR-0026 (one `handle`, every model question through `ask`), ADR-0029 (Missions),
  ADR-0033 (flow policy, rule 13), ADR-0039 (work URIs and holders)

## Context

#786 asked how PPMA could reuse agent sessions safely: a Worker owning a live session, a
partition key it never crosses, a committed surface delta since its watermark, and reset rules.
Three experiments answered the prior question, whether a live session is worth keeping at all.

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
misrouted session costs 1.2–1.45× fresh. Replaying a long tool transcript pays the hit price on
every tool step.

**#785** (the owner's real ledger, 1,511 ingested events, local models only, PR #864). 83% of real
events start new work. Skeleton links are precise when they fire (58 of 60 unique links right)
but reach only 34% of follow-ups; similarity routers reach more and misroute 6–8%. A summary
frozen at a lane's start decays to 0 recall as the lane grows; a rolling one does not. The only
reliable router is the exact ID the app reports.

**Cache facts** (csi gateway, GLM-5.3, direct calls, 2026-10-19, on #786). The prefix cache is
keyed by content, not by session: `user` and `prompt_cache_key` change nothing (25,920 of 25,950
tokens cached on a new request). It matches whole messages from the start of the request and
stops at the first message that differs: text appended inside a message gets 0 hits, while
editing the second of two messages keeps the first one's hit (12,800 cached). A cached prefix
lasts **more than 10 and at most 15 minutes** after its last use: hits after 120, 300 and 600 s
idle; all 16 probes idle 15 to 180 minutes missed in full (2026-10-20). **Use keeps it alive**: a
prefix re-used every 9 minutes hit 20 of 20 times over 3 hours while ~270k tokens of other content
passed through the gateway, and a 15-minute probe with only 2 calls in between still missed, so
this is expiry by time, not eviction. No cache crosses models: the same content sent to another
model got 0 of 12 hits (GLM-5.3, 5.3-Flash, 5.2).

**Layered deltas** (PR #871, `scripts/session_experiment/delta_layers.py`: a ~7.6k-token
surface, 14 committed deltas, 3 Workers, 108 calls; each input asks for 6 facts, some
overwritten by several deltas, while the Worker's note holds the old values).
Cost per input, miss + 0.1 × hit:

| Layout | Miss | Hit | Cost | Correct | Old value used |
|---|---:|---:|---:|---:|---:|
| **transcript**: the Worker's own message list plus the deltas since its watermark, one message each | 2,175 | 5,966 | **2,772** | 216/216 | 0 |
| **shared track**: the surface at the oldest watermark, every later delta, the note | 5,307 | 2,549 | 5,562 | 216/216 | 0 |
| **fresh**: the current full surface plus the note | 7,092 | 629 | 7,155 | 203/216 | 1 |

After a Worker's first input the transcript's miss stays at 279–424 tokens whatever the number of
deltas (about 7× cheaper than fresh). The shared track hit only while its base did not move;
re-basing it on every pruned delta made each new base a full miss. Fresh missed the whole surface
after every change, and its errors came from a note that disagreed with the surface with nothing
saying what had changed. Explicit deltas ("X is now Y") were read right every time, including
several stacked updates to one fact. The sample is small: a direction, not a rate.

So a live session is not needed to get a live session's cache hits. A checkpoint that is an
append-only message list, replayed in a fresh call, gets the same hits and stays data: committed,
inspectable, flow-checked, surviving a restart. A live session would also carry the whole
isolation burden #786 listed over engine state PPMA cannot inspect.

**The defaults, measured** (2026-10-20, GLM-5.3 on the csi gateway; six jobs plus a
timestamp-only analysis of the owner's ledger; the summary is on #786, scripts and raw rows on
the `exp/786-*` branches under `scripts/session_experiment/out786/`). They set the cache lifetime
above, the compaction threshold (point 6), the base's scope (points 2, 6), the treatment of
tool-using missions (point 2), the idle timeout and cap (point 8), retirement for mail (point 8)
and the roster preference (point 7). Samples are small: directions, not rates.

Alternatives considered: live sessions per work item (#784's numbers and the isolation cost); one
rolling session per space or per domain (the "same domain" and "unrelated" rows); a shared delta
track re-based as deltas are pruned (#871's shared-track row); fresh calls with a note (#871's
fresh row); similarity routing as the primary router (#785's misroutes); a frozen summary per
lane (#785's drift).

## Decision

### 1. A Worker is a checkpoint: pure data, one per work ID

A **Worker** is a record, not a process or a session. No engine state outlives a mission. Each
mission starts a fresh call; what carries over is the Worker's data.

Its **key** is the exact ID of one piece of work, in this order:

1. the work URI an app reports (ADR-0039: `code://github/<owner>/<repo>/issues/<n>`, a mail
   thread, a calendar event). Folding a PR or a `<n>-…` branch into its issue is the app's or
   connector's knowledge, reported as the PR's work URI; PPMA does not guess it;
2. a goal or commitment entry the dispatch is bound to (`entry:<id>`).

The **number of Workers is dynamic**: one exists for each work ID that has had a mission and has
not been retired or archived (points 7–8).

A Worker's **state**:

| Field | Meaning |
|---|---|
| `key` | the work ID above |
| `partition` | space, clearance and sensitivity labels, engine and model, tool scope, trust generation (point 4) |
| `transcript` | the append-only message list the next mission replays (point 2) |
| `handoff_note` | the last handoff note the Core accepted (point 2), kept outside the transcript until a compaction folds it into the new base (point 6) |
| `watermark` | the sequence number of the last delta this Worker has considered, appended or withheld by rule 13 (points 3, 4) |
| `status` | `idle`, `running`, `pending` (inputs wait behind a running mission); a retired or archived Worker has no live record, only its skeleton node, which carries that status (point 8) |
| `pending` | ledger event ids of inputs that arrived while a mission ran |
| `owed` | every retirement, reset or compaction that fell due while a mission ran, each with its reason, applied together after that mission's review (point 8) |
| `last_input_at`, `missions`, `size` | for the idle timer, capacity, compaction and observability |

**Worker records are Core state** (ADR-0029 point 1: the Core owns mission records). They live
under `workers/` in the space's state, are written only through `core.commit` (invariant 3), and
are on no surface: no model reads another Worker's transcript.

### 2. The transcript

A Worker's checkpoint is its **transcript**: an append-only list of messages, each stored
verbatim with its sources and sensitivity labels. It holds, in order:

1. a **base**: the partition's external surface entries **linked to the Worker's work, plus one
   hop**, rendered when the Worker was created or last compacted, and the handoff note in force
   then (none for a new Worker). The whole external surface is used instead only when it is small
   (within about 2× the scoped set). On a 300-fact surface the scoped base cost 31% of the full
   one and answered every linked and one-hop question right; linked entries alone lost every
   one-hop question. Outside its base the model never invented a value (0 of 99, all answered
   UNKNOWN), so a missing fact is visible and the mission covers it with `resources.read` or an
   ask;
2. then, as they happen, one message each: every **delta** since the previous append (point 3),
   each **input** the Worker was given, each mission's **report**, and the Core's **verdict** on
   that mission's proposals (accepted, modified, rejected, and why).

**No message is ever edited, re-rendered or removed** except by compaction (point 6): one changed
byte ends the cache hit at that message. The report is what the mission says it did and found,
at most about 200 words (#784's note size); **raw tool output is never stored**, since replaying
it pays for every tool step again (#784). Measured on tool-using missions (the five #784 lanes,
n = 10 per cell, all runs succeeded): the stripped transcript cost 0.48× fresh on a follow-up to
the same work, because the mission explored less (6.1 steps against 10.2), but 1.37× on other
work in the same project. So a transcript is replayed only for its own work ID, which is what
exact-ID routing gives (point 5).

**A report is a proposal.** The mission writes it as part of its result (`DispatchResult` gains
`report_for_worker`, `handoff_note` and `handoff_applied`, under ADR-0028 decision 2; the
`mission.run` framing asks for all three). The Core's review appends the report with the
verdict right after it, so a rejection, a modification or a calibration reaches the next mission
as a fact, never as the mission's own claim (#786's "never its own proposals as committed").
Every message inherits the sources and labels of what produced it (copied-content provenance,
#448). The handoff note is reviewed in the same review as the report: only a note the Core
accepts (possibly edited) replaces the Worker's `handoff_note`; after a rejected mission the
previous note stays. It enters the transcript only at a compaction (point 6).

### 3. The layered delta track

Every commit that changes the space's surfaces appends one **delta** to the space's track:
append-only, ordered by a space-wide sequence number, keyed to the trigger whose commit made it.
A delta holds only **committed** surface changes, never proposals. The Committer writes it in the
same transaction as the change it describes, so the track and the state cannot disagree.

A delta **states what changed**, not only the new state: "the deadline is now 24 October (was 21
October)", "the PR was merged", "entry X was retired". #871's answers stayed correct with stacked
updates and a stale note only because each change said what it replaced. A delta is rendered
once, at commit, and stored verbatim with its labels.

**A new input for a Worker** appends to its transcript every delta after its watermark (each its
own message, in sequence order, filtered by rule 13 for the partition, point 4), then the input;
the watermark becomes the newest delta's number, whether that delta was appended or withheld, so
a withheld delta never holds the track back. Several deltas may land between two inputs; every
one rule 13 clears goes. The mission then replays the whole transcript. Deltas committed while
it runs are appended with the next input or report.

**Pruning the track.** A delta is deleted once every live Worker's watermark is past it: when the
oldest live Worker is younger than the delta. Pruning the track never touches a transcript, which
holds its own copy. Retired and archived Workers hold nothing back, and the idle timeout (point 8)
bounds how long a delta can be held.

### 4. The partition key

A Worker never crosses its partition: space, clearance and sensitivity labels, engine and model,
tool scope, trust generation. The partition is fixed when the Worker is created or reset. A
message is appended only if rule 13 clears its labels for the partition's engine; a delta it does
not clear is withheld, not summarised. Rule 13 still runs **per ask**: the whole transcript is
checked against the engine the mission runs on now. If a message no longer passes (a clearance
narrowed), the Worker is reset (point 7) rather than having the message cut out of its prefix.

### 5. Creation and routing

Routing is deterministic Core code (ADR-0029 point 4: the Core keeps the routing rules); no model
is asked. When the Commander decides a DISPATCH:

1. **Exact app ID.** The dispatch's bound work (its `work` URI, its commitment's `(app, work)`
   identity, a goal entry in `about` or `sources`) names a key. A live Worker with that key and the
   same partition is used.
   A live Worker with that key in a **different** partition is never used as it is: it is reset
   into the dispatch's partition first (point 7). An archived Worker with that key is revived
   (point 8), and is reset rather than compacted if its stored partition differs.
2. **A unique skeleton link.** Otherwise, if the waking event's `about` links reach exactly one
   live Worker's work, and that Worker's partition is the dispatch's, that Worker is used. Links
   that reach two or more Workers are a conflict, and a single link to a Worker in another
   partition does not count: both go fresh. A link never resets or re-partitions a Worker; only an
   exact key does (rule 1).
   Other relation types remain context, not work identity (#2165): a failure that `contradicts`
   a broad goal or supplies evidence about it must not queue an independent retry on that
   goal's Worker. Exact-key work remains serialized even when its execution is unconfirmed.
3. **Fresh.** Otherwise the mission starts fresh. If the dispatch names a work ID that no live or
   archived Worker holds, a new Worker is created for it, with a base rendered now and the current
   sequence number as its watermark (as at a compaction, point 6); with no work
   ID it is a one-shot mission and leaves no Worker (nothing would key it).

Similarity routing (#785's rolling-summary match) is not built. If it is added later, it may only
suggest a Worker, shown to the Commander as a candidate, never route on its own; a summary frozen
at a Worker's start is never used.

### 6. Compaction, in batches

A transcript that passes a **size threshold** (tokens; default **2× the base**, configurable) is
**compacted once**: the Worker's `handoff_note` (the last note the Core accepted) and a new base
rendered now replace the whole transcript, and the watermark becomes the current sequence number.
The base is measured from a floor (`PPMA_WORKERS_COMPACT_FLOOR`, default 2000 tokens), so a small
base does not compact on one or two missions alone: with a base near 250 tokens a mission's input,
report and verdict alone pass 2×, and the next mission then reuses no transcript (#1010).
Compaction is the one point where a Worker's prefix changes, so it happens in one batch, never a
delta at a time (#871: re-basing on every pruned delta lost most of the hits). The next call
after a compaction pays one full miss, about what fresh costs.

**The threshold.** An input costs about `d + (1 − 0.9p)·S` for a transcript of S tokens, d new
tokens and a chance p that the input arrives while the cache holds the transcript. The optimum is
1.5–3× the base for p ≥ 0.5; 2× was within 16% of it in every case tested, 4× cost 12–66% more.
The owner's ledger gives p ≈ 0.6–0.7 (58–71% of follow-ups on one work ID within 10 minutes). For
a Worker whose inputs mostly arrive after the cache expired (p ≲ 0.3) the threshold is 1.5×, or
its missions go fresh: at p ≤ 0.2 a fresh call beats every threshold. Size did not hurt correctness (72 of 72 right
from 2× to 16×), but output did: on a transcript 8–16× its base GLM-5.3 reasoned 5k–15k tokens
per input at full price, and at 124k prompt tokens one call spent its whole 8,192-token output
on reasoning and answered nothing.

**The handoff note at compaction carries no value the new base supersedes**, or is dated so the
base wins ("as of delta #N; the base supersedes it"). A new base plus a note holding older values
took the note's values in 2 of 3 runs at 4× (0 of 6 right), while the grown transcript, which saw
every delta state its change, never did.

A Worker revived from the archive, or one whose missing deltas were already pruned, is compacted
the same way before its next input.

### 7. Resets

A **reset** is a compaction (point 6) that re-renders the base for the Worker's partition, now or
a new one, and drops the handoff note unless rule 13's check against the new partition's engine
clears it; a trust generation change and topic drift always drop it. It is triggered by:

- **a trust or model change:** the engine the mission would run on differs from the partition's
  (a different model, a roster that picked another engine, #855), or the engine's trust
  generation changed, or a clearance narrowed (point 4). The Worker is re-partitioned, and its
  note survives a model or clearance change only if rule 13 clears it for the new engine;
- **a partition mismatch:** a dispatch names the Worker's key in a partition that differs in any
  field, tool scope or labels included (point 5 rule 1, a live or a revived Worker). The Worker is
  re-partitioned, and its note survives only if rule 13 clears it for the new partition;
- **topic drift:** the mission reports its transcript did not apply (`handoff_applied: false` in
  its result), or the Core rejects two missions in a row on the Worker.

**The roster prefers the Worker's engine and model** (#855), since a switch always costs a full
miss of the base (no cache crosses models). #855 maps difficulty to a model, so preferring only
the engine kind would still reset a Worker between an easy and a medium follow-up. The roster
keeps the Worker's engine and model when it is checked in and available, its trust clears the
dispatch's labels, its trust generation is unchanged, and it is at or above the difficulty's tier:
a hard dispatch is never downgraded to keep a Worker. The effort level still follows the new
dispatch. Otherwise the roster picks as it does today and the Worker resets with reason `model`.
The preference travels as an opaque `DispatchEnvelope.preferred_engine`, copied from the
Worker's partition, read by `choose(..., preferred_engine)` in
`hyper_agent/adapters/harnesses/roster.py`; no engine name enters `ppma.core`. The string names
the engine kind and its model, never the effort (Amendment 2 moved the trust generation out of
it); the generation is a stable fingerprint of the pinned `EngineTrust`
(`hyper_agent/ports/trust.py`), so it changes exactly when the level or the cleared labels do.
It travels beside the identity as `DispatchEnvelope.preferred_trust_generation`, and the Core
writes back what the roster ran (`DispatchResult.engine`, `model`, `trust_generation`, #1006,
#1054).

**Staleness is not a reset.** A commit that supersedes what an earlier message said reaches the
Worker as a delta that states the change (point 3), which #871 found the model reads correctly; a
reset would only throw away the cache. If the size threshold is reached, compaction folds the
change into the new base.

### 8. Concurrency, retirement, the idle timeout and the cap

**One mission per Worker.** Sequencing is strict **per Worker**, not per space or per lane. The
Runtime's lanes stay as they are: the `dispatches` lane is still the pool that runs missions for
many Workers at once, and nothing about the `interactive` or `background` lanes changes.
Serialisation uses the Core's existing optimistic validation on the Worker record. A DISPATCH for
a Worker that is `running` or `pending` does not start a second mission: the Core commits the
input onto the Worker's `pending` list. When the Core reviews the running mission's result, it
appends the report and verdict and, if inputs are pending, starts one next mission with each of
them appended in ledger order. Two decisions racing for one Worker conflict on its record
version; the loser re-reads and becomes pending. Once #170 adds the mailbox (ADR-0029 point 5),
a running mission may instead be sent an input directly; until then, pending inputs wait.

**Nothing changes a running Worker's transcript under its mission.** A reset (point 7), a
compaction (point 6) or a retirement that falls due while a mission runs is committed in the
Worker's `owed` field and applied only after the Core has reviewed that mission's result and
appended its report and verdict to the transcript it ran on. Owed operations accumulate,
none overwrites another, and every reason is counted. Then, in this order: an owed retirement
wins (pending inputs go back to the Commander); else one reset if any is owed, otherwise one
compaction if owed; then the next mission for the pending inputs. A reset's target partition is
not stored: it is worked out when the reset is applied, from the next pending dispatch and the
engine, trust generation and clearances in force then. The in-flight mission is never
cancelled by any of these; stopping it stays the Core's ordinary decision.

**Retirement is event-driven**, the commit of the event that closes the work: the app reports it
closed (`app.holder` with `closed: true`, ADR-0039; an issue closed or a PR merged), which already
retires the commitment with no model involved; or the commitment or goal entry the Worker is
keyed by is retired or reached. Mail follows the same contract once its connector reports
holders, as `connectors/code` does (a connector follow-up, no contract change): work URI
`gmail://thread/<threadId>`, one `app.holder` per thread when it changes, `closed: true` on
archive or trash; a reply or a read is a delta, and silence is never a close.
The Worker becomes `retired`, its handoff note, verdicts and partition are written into the
skeleton as a `worker` node linked to the work's entry and to its missions (explain and export
read it; no model does), and the live record with its transcript is deleted.
A pending input on a retiring Worker goes back to the Commander as an ordinary wake.

**Idle timeout.** A Worker with no input for the idle timeout (default 7 days, configurable) is
archived (on the owner's ledger, 3 → 7 days halves revivals, 5.2% → 2.8% of follow-ups; 14 days
gains about a point and keeps ~30% more Workers live): the same skeleton node, live record
deleted, so it stops holding deltas back.
The timeout is a committed timer intent, reconciled after a restart like any other timer. A new
input with an archived Worker's key revives it from the skeleton node, which keeps its partition:
it is compacted (point 6) if the dispatch's partition is the same, and reset into the dispatch's
partition (point 7) if not.

**Capacity cap.** At most 512 live Workers per space (configurable). Over the cap, Workers are
archived longest idle first (by `last_input_at`), then fewest missions, rather than a new one
refused. A `running` or `pending` Worker is never evicted. On the owner's ledger, work IDs with
follow-ups peaked at 430 live under a 7-day timeout (p95 385), mostly from the first code
backfill; these are upper bounds, since they count events on a work ID, not missions.

### 9. Prompt layout and when it pays

A mission's request is the transcript replayed in order, stable and shared parts first:

1. the `mission.run` framing, tool definitions and the answer schema (identical for every
   mission on that engine);
2. the base;
3. every later message in append order, each its own message;
4. the newest input, with `NOW`, last.

The input a Worker keeps for a mission is the exact body the harness sent
(`DispatchResult.sent_input`), not a re-rendered summary, so the next mission's request extends
the previous one verbatim (Amendment 1).

Nothing is appended inside an earlier message. The cache saving needs the next input to arrive
within the cache's lifetime: budget a full miss for any input more than about 10 minutes after
the Worker's last call (the lifetime is 10–15 minutes, renewed by use). PPMA sends no keep-alive
calls: over 3 hours they cost about 2× the one miss they avoid. Bursty
work (a mission's follow-ups, a thread with fast replies) gets #871's ~7× saving; work touched
once a day misses in full, about fresh's cost, and keeps the correctness gain of explicit deltas.

### 10. Restart and observability

Everything here is data: Worker records with their transcripts, pending inputs and owed
operations, the delta track and the idle timers are committed state, so a restart keeps all of
it. A mission cut off by the restart resumes as ADR-0029 point 1 and #171 already say; its Worker
stays `running` until the Core reviews that result, then applies what is owed and starts the
pending inputs.

`/_local/status` gains a `workers` block per space: counts by status (idle, running, pending),
pending inputs, retired and archived today, compactions and resets by reason (size, revival,
model, trust, clearance, partition, drift), routing by rule (app ID, skeleton link, fresh,
conflict), the delta track's length and size, the age of the oldest live watermark, and cache
read and write tokens of mission calls (#776).

### 11. Scope and invariants

- **Missions first.** Workers apply to `mission.run` only. The Core's asks (`ingest.*`,
  `command.*`, `converse.reply`) stay fresh, single-turn asks; they get the stable-first ordering
  of #783 and nothing else, unless #782 and #783's data argue for more in a new ADR.
- **Extract stays surface-free:** no delta, base or transcript ever enters `ingest.extract`.
- The Epistemic Core is the sole commit authority (Worker records and deltas are written by
  `core.commit`); a Worker's mission still only proposes (invariant 4: `ppma.missions` reads no
  memory, it receives the transcript as envelope context); rule 13 applies per ask.
- A live `--resume` of an engine session is out of scope; the transcript already gets its hits.
- No north contract change: Workers, transcripts and deltas are internal.

## Consequences

- Easier: no engine state to isolate, invalidate or resume; a checkpoint can be read, exported and
  explained like any record; routing never asks a model; a restart loses nothing; follow-ups on
  one work item cost a fraction of a fresh call while the cache lasts.
- Harder: every surface commit also renders a change-stating delta, and the track needs pruning;
  transcripts are stored per Worker and compacted; missions must write a short report, a handoff
  note and a `handoff_applied` flag; dispatches on one work item queue behind each other.
- Built in this order: the delta track in `core.commit` with pruning; Worker records, transcripts,
  routing and per-Worker serialisation (`core/workers/`, the Runtime's dispatch runner reading
  them); the `DispatchResult` fields; compaction, resets, retirement, idle timer, archive and cap;
  `/_local/status`. Each step is its own issue under #677 phase 2.
- `ARCHITECTURE.md` (§2.3, §3 Missions) is updated when the first step lands, not by this
  proposal.
- Follow-ups outside this ADR: the Gmail connector's holder reports (point 8; its history sync
  asks only for new messages today, so it never sees an archive); `preferred_engine` in the
  roster (point 7).
- Open, to settle with data: the exact cache lifetime between 10 and 15 minutes; whether other
  models and gateways (Claude, OpenAI) keep the same prefix rules and lifetime (DeepSeek's rule is
  now known, Amendment 1); the correctness rates at larger n (every measurement above is one
  model, small samples, and one user's ledger with 2.3 days recorded live).

## Amendment 1 (2026-10-21, #1009): the input kept is the body sent

DeepSeek-V4.1-Flash on the csi gateway caches whole earlier requests in 64-token units and hits
only when a new request starts with an entire earlier one: measured on #1009, an extended request
hit 2,176 of 2,277 tokens, while the same system message and base with a different ~600-token tail
hit 0. GLM-5.3 matches whole messages from the start (point 9). So the INPUT a Worker keeps for a
mission is the exact last user message the harness sent — `DispatchResult.sent_input`, the
rendered body with `NOW` included — not a re-rendered `Mission:` summary; mission n+1's request
then extends mission n's verbatim, which is a hit under both rules. Pending inputs that never ran
keep the rendered `Mission:` text: they were never sent, so there is nothing to extend. With a
transcript the answer schema is therefore in the system message, after the framing and EFFECTS,
and the body closes with a short pointer to it, so the kept input is only the mission's own
GOAL/CONTEXT/COMPLETION/DEADLINE/NOW and question. The schema is the same ~500 tokens for every
mission, which would otherwise be re-sent as fresh input each time and push the Worker toward
compaction (point 6), whose rewrite of the prefix loses the cache.

## Amendment 2 (2026-10-22, #1054): the fallback names its engine, and trust travels beside it

When nothing is checked in, the fallback harness answers (point 7, #855). That run recorded no
engine, so the Worker's partition stayed as it was and no `model` reset was counted — even though
the fallback is a different engine from whichever roster engine ran last, which point 7 says must
reset. The fallback now names itself on the result (`FallbackEngine` in `roster.py`): `fallback`
for the main agent, or the one engine bootstrap knows it runs (its kind, its pinned model and its
trust generation). A Worker records it like any roster engine, so a switch between the fallback
and a roster engine resets with reason `model`, in either direction, and two fallback runs at the
same generation do not reset.

For that reset to be reported as `model` rather than `trust`, the trust generation no longer rides
inside the engine string. `DispatchResult.engine` and the Worker partition's engine are the
identity alone, `<kind>[@<slot>][:<model>]`; the generation is its own field, written back from
`DispatchResult.trust_generation` and passed to the roster as
`DispatchEnvelope.preferred_trust_generation` (records, runtime and `DispatchRequest` carry it
beside `preferred_engine`). `reset_reason` compares engine and model first and the generation
only when both agree: a pin is meaningless across engines, and the fallback's zero against a
roster engine's fingerprint would otherwise always land on the trust branch. The roster still
accepts a partition stored by the earlier form, dropping a trailing ` trust=<n>` when it parses
the identity; the Core's write-back drops it too, before comparing, so a Worker written before
this amendment keeps its engine and is not reset by a spelling difference on its first review.

Where bootstrap has the engine manager, the fallback's identity is read from the configured main
engine before each fallback run — before the mission starts, so a settings change during a long
mission cannot rename the engine that answered — rather than fixed at construction. That engine's
model and trust can change at runtime (settings update the proxy without a restart), so a run
names the engine it actually ran; an `openai` slot keeps its slot in the identity
(`openai@main:<model>`). A dispatch record written before this amendment carries the generation
only inside `preferred_engine`; when `preferred_trust_generation` is absent the roster reads it
from the old suffix, so the keep is still gated by the pin the record was built under.
