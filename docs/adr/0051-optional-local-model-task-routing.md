# ADR-0051: Optional local models, task admission, API-only control and measured performance

- Status: Proposed; owner-confirmed operating requirements are identified below. This document does not claim the owner accepted every implementation detail.
- Date: 2026-10-27
- Related: #773; ADR-0008, ADR-0026, ADR-0028, ADR-0033, ADR-0040, ADR-0044
- Supersedes: the implementation plan's converse-only rollout and 30-second/15-second timing choices, not an Accepted component-boundary ADR.

## Context

Installing a local model did not make PPMA's normal background work use it. The initial router
accepted only `converse.reply`. On the owner's installation, 155 completed asks were excluded as
`other-task`; the local preference dial could not affect them. A later content-free log window
matches the process tally exactly: 160 completed asks, 179 physical calls, 4,894,655 input and
317,769 output tokens. `command.decide` accounts for 46.26% of those tokens,
`ingest.jurisdiction` 34.64%, `command.exit_check` 12.59%, `ingest.gate` 3.03%,
`ingest.extract` 2.67%, and `ingest.intake` 0.81%. Cached input is 2,999,424 tokens;
raw token percentages are not monetary savings. This is one observed session, not a workload benchmark.

The installed Qwen3 8B daemon was serving a 4,096-token context. Many observed tasks require more
input than that. Simply widening the task whitelist can send truncated context to a model and
produce plausible but incomplete output. The previous router also gave the first engine at most
15 seconds: a local model could still be generating when PPMA switched to the API.

The owner has explicitly requested broader local work, per-task token/capability analysis,
tokens/second in the home screen's bottom-right statistics dock, and a **120-second total
interactive wait**. The owner also explicitly requires **API-only to send no local inference**, not
even on API failure or for shadow learning. Local installation remains optional. These operating
requirements are confirmed; the staged technical admission below remains a proposal for review.

Alternatives considered:

- Leave local inference restricted to conversation: gives no benefit to a background-only workload.
- Send every task to an 8B model at preference zero: ignores context, output contracts and the
  consequences of dropping information or choosing an action.
- Route in Core: duplicates engine selection and violates the existing responsibility split.
- Treat schema validity, model confidence, API agreement or speed as proof of correctness: none
  establishes factual/decision correctness.

## Decision

### 1. Responsibility and state ownership

HyperAgent owns technical engine selection, transports, task/media/context admission, shape
validation, measured performance, and at most one target switch per ask. Core continues to own
task framing, facts, semantic checks, calibration and every authoritative commit. Runtime owns
arrival deadlines, queueing and lifecycle. API/GUI only transport/render safe observations.

A local model returns a proposal through the same `ask` boundary as an API model. It receives no
new tool executor, storage writer, direct Commander entry or ability to commit. Missions and
Workers' Harness execution are not replayed through this router (ADR-0044/ADR-0029).

No vendor SDK, Core import in an adapter, second ingestion path or north-contract change is
introduced. Changes to shared south-port settings remain subject to ADR-0028's Core review and
conformance requirements; changing a numeric setting is not permission to weaken those rules.

### 2. Explicit modes and preference

| Setting | First choice | Local fallback/shadow |
|---|---|---|
| Routing disabled | Existing main/S1/task routing | None |
| Dial 100: **API only** | API/main | None, including API outage |
| Dial 0: **Local first** | An eligible local engine | API may answer one local failure |
| Dial 1–99 | Evidence/cost/latency policy | One qualified target switch; optional shadow |
| No local installation | Existing API path | No download, start or implicit installation |

Preference never grants data clearance. Every physical send still checks the original sensitivity
labels and its engine's trust. A local/API peer pair must not be the same endpoint and model.
API-only is a hard local-send prohibition, not merely a preferred ordering. It also cancels pending
shadow work. A change to API-only must prevent a not-yet-started local fallback/shadow from an
older request snapshot; already published output is never replayed to another engine.
The prohibition applies before a physical send. An already-dispatched foreground call may finish
under its original deadline; changing a preference does not replay it or kill its runtime. Pending
and running shadow work is cancelled. Retaining loaded weights/observing CPU is not inference.

Policy semantics receive a new version. An old config is not silently interpreted under a new
meaning: preserve its settings for display, require the existing preference-save migration, and
keep it API-only until saved. The owner's explicit 120-second choice is applied to this installation
through the supported settings API rather than by editing its JSON behind the running server.

The concrete policy version is `local-first-core-v3`: default `enabled=false`, `strictness=100`,
`interactive_deadline_seconds=120`, `max_target_switches=1`, and shadow disabled. In API-only
mode an absent main peer is an explicit unavailable result, never permission to use local/S1.
Explicit owner install/test actions are separate from automatic inference: the mode prohibits
automatic local foreground, fallback, shadow and refresh-triggered inference. Installing a model
does not implicitly move the dial away from API-only.

```mermaid
flowchart TD
    C[Core AskRequest] --> M{Routing mode}
    M -->|disabled| E[Existing engine chain]
    M -->|100| A[API peer only]
    M -->|0 to 99| T{Admitted task?}
    T -->|no| E
    T -->|yes| F[Check context, media, clearance and deadline]
    F --> O[Choose first eligible peer]
    O --> L[Local or API bounded ask]
    L --> V{Original answer shape valid?}
    V -->|no| R[One bounded shape repair]
    R --> V2{Valid or switchable failure?}
    V2 -->|valid| P[Return proposal to Core]
    V2 -->|failure and budget remains| B[One other eligible peer]
    V -->|yes| P
    B --> P
    P --> K[Core semantic checks and Committer]
```

The diagram abbreviates failure exits: hard budget/configuration failures propagate; an invalid
backup fails rather than publishing a proposal. A Core semantic rejection after return does not
silently start a second router pass or resurrect a discarded answer.

### 3. Staged task admission

| Task family | Model demand / wrong-answer consequence | Initial rollout |
|---|---|---|
| `converse.reply` | Grounded answer over supplied memory; no actions | Keep existing support |
| `ingest.gate` | High recall, categories and temporal/negation understanding; false noise loses an event | Enable only with room/media checks and monitored evaluation |
| `ingest.extract` | Faithful structured extraction, identities/dates/negation, no fabricated records | Enable with the existing schema and Core checks |
| `command.exit_check` | Temporal relevance; a false let-go removes an entry from attention | Remain API: the local feasibility probe failed a pending-item case |
| `ingest.intake` | Extract the owner's facts and bind legal verbs | Enabled in v3 with Core argument contracts and synthetic identity/negation anchors |
| `ingest.jurisdiction`, burst jurisdiction | Reconcile claims with existing state | Remain API: a repeated-claim anchor still created a duplicate observation |
| `command.decide` | Cross-entry constraints, tools, plans, holders and action risk | Enabled in v3 at owner-selected local-first with required context and dedicated safety/action anchors; not a quality certificate |
| Batch/burst/trim | Long inputs/outputs; omissions can remove or distort memory | Separate evaluation and original longer budgets; not blanket-enabled |
| `mission.run` / Harness | Potential tool effects and task state | Excluded |

The initial v2 cohort was conversation, gate and extraction. V3 adds owner intake and Commander
decide; it still does not enable all `ingest.*` or `command.*`. The API-only mode bypasses this entire admission path. Default routing remains off.
The dial at zero is an explicit local-first trial where technical admission permits; it is not a
quality certificate. Intermediate positions remain conservative until matching task/model/framing/
context evidence and a priced foreground path justify local-first. No cold-start score is invented.

A manual local-only synthetic probe on this machine used the real Core framings/answer schemas
but simplified contexts: gate and extraction passed four predefined checks; one of the two exit
checks incorrectly retired a future pending registration, while emitting valid JSON. Its simplified
`NOW` block is not a production-shaped workload, so this is neither a production failure rate nor
a certification. It is a concrete counterexample to schema-as-quality and leaves exit checks
excluded pending representative temporal/negation anchors. The probe triggered no app action or
Core commit.

The next cohort requires Core-owned anchors for the exact task, input class and contract, including
negative and conflict cases. Do not take a text-reply score as permission to route a Commander
decision. Task/name/framing, model digest, runtime build, context and quantization changes invalidate
the corresponding evidence. A small installation probe is transport evidence, not this admission test.

### 3a. Quality profiles and the middle of the dial

Keep two independent scores: agreement with a technically valid API reference, and correctness on
frozen Core-owned anchors. The first measures substitutability, not truth. A task rubric may mark
a pair equivalent, different or uncomparable; unjudgeable answers cannot count as passes. Exact
JSON equality and text similarity alone are insufficient for dates, negation, identity or actions.

The existing profile prerequisites are at least 50 reference pairs, judged coverage at least 80%,
at least 30 independent anchors, and an assessed critical-failure count. Admission additionally
requires **zero unresolved critical failures**, the anchor lower bound, a task-specific rubric,
and a versioned forecast of the full foreground path's API cost and latency. Meeting a sample
count is not itself a quality pass. Use 95% Wilson lower bounds for agreement and anchors, rather
than a raw success percentage; a missing bound remains unknown.

For position `s` in 1–99 the existing scoring kernel is:

```text
lambda(s) = s / (100 - s)
r_local = max(1 - agreement_lower_bound, 1 - anchor_lower_bound)
J_local = E[API_cost | local_first] / C_api_reference
          + 0.25 * E[foreground_seconds | local_first] / 30 + lambda(s) * r_local
J_api   = E[API_cost | api_first] / C_api_reference
          + 0.25 * E[foreground_seconds | api_first] / 30
choose local first only if eligible and J_local < J_api
```

The 30-second denominator is retained as the original score's **reference scale**, not a request
timeout. The new wait bound is 120 seconds. The weights are engineering initial values, not
measured advantages. Costs include repair, expected fallback and amortized comparisons; local-first
is not free when it calls the API afterward. A tie stays API-first. Holding all evidence fixed,
raising the dial can only reduce the set choosing local first; it promises no token-ratio split.

**Implementation limit:** the current router passes no admitted profile or priced forecast to
this kernel. Thus 1–99 currently stay API-first, with eligible local outage backup and opt-in
shadow collection. Automatic learned promotion is future work; neither the dock's savings counter
nor a few synthetic feasibility probes enable it. Zero explicitly selects the local-first trial;
100 has the hard prohibition above.

Shadow sampling is opt-in and deterministic by request ID/cohort. Existing defaults are warmup
rate 1.0 for the first 50 references and steady rate 0.1 afterward; record the selected probability
with each sample. The queue is bounded and sampling must not delay the foreground response. Store
the original request/answer pair only in the private local shadow store, never in safe counters.
Only compare matching space/task/contract and local/API identities. A contract digest includes
framing version, task, instructions and answer shape. Unknown runtime/digest/context evidence
cannot inherit a known model's score. Model downloads or a successful `OK` probe do not create one.

### 4. Context and hardware admission

For a known Ollama binding, the local adapter uses the native chat API and explicitly requests a
bounded context window on each inference. Select a window against reviewed model geometry and
physical-memory headroom, and retain a conservative window for unknown models. Do not infer RAM
fit from model download size. An external daemon is not killed/reconfigured globally, and no
other model is downloaded or selected without the owner choosing it.

The requested native choices are 40K, 32K, 16K, 8K and 4K, capped by reviewed catalog context and an
80% physical-memory fit using weights, KV geometry, runtime and slot headroom. Unknown models or
unknown RAM use 4K. This is a fit calculation, not a guarantee against live pressure.

Expose native `request_context_tokens` separately from installation `context_tokens` and measured
`context_room_tokens`. A measurement
from another model or a 4K load cannot describe a new 16K/32K request. Preserve the distinction
between a requested/advertised window and measured usable room. Background tasks with unknown
room/capability stay on the API rather than gaining admission through an unknown limit. For a native
request window, reserve the task's output cap (4K when unspecified) plus 512 framing tokens inside
it before comparing the estimated complete input. Legacy measured input room remains a separate
limit. Background tasks require at least an 8K known window; with no eligible API they refuse
before sending rather than answering a known oversized/unsupported request.

Installation stays optional and distinct from routing. The chooser inspects architecture, CPU,
RAM, acceleration and free disk, filters the reviewed/pinned catalog, and offers lightweight,
balanced and stronger candidates only where feasible. Selecting a dropdown item is a draft;
installing is the owner's explicit action. Recheck machine/disk compatibility, resolve the pinned
model digest, and use the existing idempotent download/verify/benchmark/attach job. A completed
transport probe produces ready-but-unprofiled installation evidence, not task-quality admission.
Reuse an already-running compatible loopback service as external; restart/delete only resources
whose ownership the install record proves. Switching a verified installed model reuses attach,
preserves API credentials and the dial, and invalidates old binding measurements/profile identity.

Keep the complete request, labels, history and attachments when switching. Do not shorten or drop
context in HyperAgent to make a task fit; Core's existing relevance slices/reduction own context
selection. Context estimates are not exact tokenization, so a local response reporting evidence of
truncation must not be published as complete. Unsupported media, room or a bounded resource refusal
routes to the API before a local send when possible.

### 5. Deadlines, waiting and cancellation

The interactive absolute deadline starts on Runtime acceptance, before queueing, and is at most
**120 seconds**. Core and HyperAgent inherit the same instant; no stage or retry obtains a fresh
120 seconds. An explicit shorter caller deadline always wins.

For a local-first 120-second reply, reserve about 25 seconds for an API backup and 5 seconds for
finalization, leaving up to 90 seconds for the local first attempt. A backup may use unused time
left by an earlier fast failure. With only one eligible engine, give it the usable remaining time.
Scale down for a shorter caller deadline; do not retain the former fixed 15-second local ceiling.
(**Superseded by Amendment 4**: the 120 s is the local wait, the reserve comes out of it, and the
API leg is no longer handed either the leftover or a slice.)

Background asks keep their own task budget/deadline and the existing call-policy default; do not
apply the interactive 120-second cap to a 240-second trim or other longer task. Queueing for a local
slot, model load, prompt evaluation, generation, repairs and backup all consume their enclosing
bound. Compare observed latency within a task/engine cohort, not a global mixture of unrelated
tasks, and do not permanently condemn a model from one censored timeout.

Native Ollama inference uses asynchronous, bounded HTTP streaming. Cancellation closes that call's
response/connection and prevents late output publication; it never kills somebody else's daemon.
Keep at most one engine switch and the existing one schema repair per engine. Budget exhaustion
is not an engine outage; do not spend a new budget by switching after a hard budget refusal.

### 6. Quality and failure policy

The local answer must satisfy the original answer shape. A shape failure may receive the existing
one bounded repair; a remaining shape failure can switch once to the API inside the same bound.
Record physical sends and reported usage from unsuccessful/repaired legs as well as the winner.
Usage absent after a failed transport is unknown, not zero measured spend; counters are reported
tokens, not an exact invoice. Cache/cost completeness must not become known by summing unknowns.

Schema validity establishes structure only. Core remains responsible for known categories,
references, temporal constraints, allowed verbs/tools, holder/flow rules and authoritative effects.
An API answer is a comparison reference, not ground truth. Shadow disagreement means disagreement;
arbitration/anchors determine correctness. Free text without a rubric stays uncomparable. No local
self-reported confidence becomes Core's calibrated confidence.

The implemented quality backup detects observable shape/truncation failures after repair. A
well-formed but false answer can still pass: the router has no factual oracle. Existing Core
checks can reject illegal references/verbs and constrain effects, but do not prove every fact or
catch every false `noise`/`let_go`. Semantic-rejection feedback and calibrated automatic promotion
need the next Core-owned rubric slice; they are not claimed as implemented here.

Evaluation must separately measure important-event recall, extraction factuality/completeness,
exit-check false retirement, legal jurisdiction deltas, and decision/action correctness. A handful
of synthetic local probes demonstrates feasibility only. Broad production quality/savings claims
require held-out cases and observation of the same workload and time window.

### 7. Observation and the bottom-right dock

Extend content-free per-task accounting with separate live and replay input/output totals, calls,
cache reporting and failures. Do not reconstruct future stage usage by dividing a total by call
counts. Restart resets these process-local observations; historical source evidence stays separate.

The local performance observer records **generation tokens/s = eval_count / (eval_duration / 1e9)**
from the same native Ollama call's final usage event. It is not input+output divided by wall time,
not a count of streaming chunks, and not a separate benchmark run on every refresh. Runtime output
token counts may include reasoning tokens. No complete runtime measurement means unknown, not zero.

The home dock keeps compact numeric rows: Session, Total, Local saved, CPU/RSS, and local speed.
Local speed describes the latest valid measured generation sample, expires after ten minutes, and is invalidated
on model/binding changes. Failed/cancelled completions retain a still-fresh valid sample;
old-binding callbacks cannot overwrite a new model's sample.
the first observation/unsupported data shows `—`. The existing two-second cached read-only metrics
endpoint supplies it; refreshing the dock never calls, loads or benchmarks a model. API-only does
not start local inference for observation. CPU 100% means one core; RSS is service process-tree
resident memory, not model-file bytes or complete GPU accounting.

### 8. Test and rollout gates

Offline tests use fake agents/transports; no real model calls enter `make check` or PR CI.
The integration PR targets `independent_feature/local_llm` and is merged after required checks
pass under the owner's explicit instruction. Live local measurements are separate, bounded,
synthetic and labelled; they must not trigger app commands or use production messages as fixtures.

Required cases include:

1. Each initial-cohort task routes locally at zero when technically eligible; higher cohorts and
   mission execution retain their existing path and deadline.
2. Disabled/100 settings make zero local foreground/shadow sends, including API errors, absent
   API, an old queued shadow and a mode change before a fallback starts.
3. A local answer taking more than 15 seconds but within its new slice succeeds without API;
   a true timeout/remaining shape failure switches at most once and charges all sends.
4. A shorter caller deadline is inherited; queue/repair/backup share it; background 240-second
   budgets are not cut to an interactive budget.
5. Oversize/unknown background room, unsupported media and hard budget/clearance refusals retain
   complete context and do not widen what can leave the machine.
6. Native HTTP uses loopback only, no proxy/redirect; a cancelled stream closes, bounded body/line
   limits apply, incomplete output is not published, and malformed usage cannot create a speed.
7. Per-task live/replay totals reconcile; native timing gives the expected tokens/s; model changes,
   no sample and failed/stale metric reads remain unknown.
8. Chinese/English compact dock, narrow viewport, model switching and API-only wording work without
   overlap; cleanup cancels the new observation work.

### 9. State, observation API and recovery

| State | Owner / location | Lifetime and restart behavior |
|---|---|---|
| Engine bindings, dial, shadow opt-in, trust pins | Bootstrap settings, private `engines.json`, atomic mode-0600 write | Durable; restart restores owner choices; old policy requires save migration |
| Provider credentials | Existing OS vault | Never copied into routing JSON, metrics, prompts to local, or diagnostics |
| Catalog selection and install jobs, ownership, context evidence | Existing `local-installs.json` and install control plane | Durable; idempotent install/resume/attach; foreign daemons and weights are not adopted/deleted |
| Foreground/live/replay stage tokens, routing/savings, latency cohort | HyperAgent in-process tally | Restart resets; no new Core state or durable ledger writes |
| Shadow pairs and comparison coverage | Existing bounded private in-memory `ShadowPairs` | Restart forgets; no durable learned profile/automatic promotion is claimed |
| CPU/RSS cache and native generation sample | Process-local resource/performance observers | Restart/model change resets; CPU samples are cached, speed expires after ten minutes |
| Business facts, surfaces, decisions and execution outcomes | Existing Core Committer and Storage | Same provenance, atomicity and recovery as API answers |

Use existing owner/loopback/Origin-protected `/_local/routing` settings and local-install routes.
`GET /_local/status.inference.tasks` adds per-task live/replay input/output counts; the notation
means the `inference.tasks` member of the status response, not a new URL. The cached
`GET /_local/metrics/local-runtime` object adds `tokens_per_second`, `speed_sampled_at`,
`speed_source=ollama_eval` and `generating` where observed. No runtime timing means null/absent;
never synthesize it from character counts. These local observation additions do not change the
published north contract.

Keep the user's current binding/model and API credential on upgrade. A local HTTP cancellation
or model failure does not delete weights, kill a foreign runtime, change the preference or commit
partial proposals. If API-only cannot reach the API, return the existing unavailable/error path.
Disabling routing is the immediate rollback to the existing engine chain; no memory migration is
needed. Existing cassettes keep their per-engine namespaces, with the new policy version preventing
an old route identity from silently substituting a different policy.

Implementation map: `local_policy.py` admits task keys; `local_router.py` owns ordering/bounds;
`ollama_client.py` owns native HTTP; `local/performance.py` observes native timings;
`bootstrap/engine_runtime.py` builds/binds peers; Runtime starts the interactive deadline;
`tally.py` counts by task; `local-resources.js` renders the dock. None imports Core from an adapter.

## Consequences

Local inference becomes useful for a background workload without assigning business authority to
HyperAgent. First-cohort token opportunity is measurable, but it is a subset of the observed work:
gate/extract together are 5.69% of raw tokens (27.5% of completed asks) in the cited snapshot.
Adding exit checks would raise that opportunity to 18.29%, but the observed false-retirement case
keeps them excluded; this is not an 81% cost reduction.
Commander/jurisdiction dominate the remaining workload and require stronger context/quality evidence.

Longer local waits trade latency for fewer premature fallbacks. Native inference adds a transport
to maintain and test, but supplies cancellability, explicit context and honest generation speed.
API-only is deliberately asymmetric with local-first; UI, policy version and migration must all
say so. Existing Accepted ADRs and Core's final authority remain unchanged.

References: [Ollama usage metrics](https://docs.ollama.com/api/usage),
[native chat API](https://docs.ollama.com/api/chat),
[HyperAgent scope](0028-hyperagent-scope-ports-and-failures.md),
[flow/trust](0033-flow-policy-labels-clearances-engine-trust.md).

## Amendment 1 — Core-owned conversation context and token cost (#1649, 2026-10-27)

A standalone `你好` still skipped local inference after the initial rollout: converse attached the
entire external surface. One owner reply reported 41,800 API input tokens while the conservative
local estimator reported about 105,150 against a 32,768 window. Different tokenizers/estimates are
not interchangeable; those figures are not a measured local-token count or an error ratio.

Core now selects the reply view before the existing ask boundary, for API and local peers alike.
Only a standalone greeting (`你好`, `您好`, `嗨`, `hello`, `hi`, `hey`, optional punctuation) uses
an empty memory view. `好`, `好的`, `OK`, `do it`, or a greeting followed by a question/request do
not take that path. The complete user turn, language, SENSITIVE stamp and arrival deadline remain.
This is context selection, not a hard-coded reply or a second reasoning/ingestion path.
Standalone greetings also skip recent file artifacts and the Mission status listing; neither is
needed for a greeting. Other turns retain their existing artifact/Mission evidence path.

Clearly targeted factual replies use the existing Core closeness selector with an 8,000 estimated-token surface
budget. Small surfaces remain complete. Keep whole records, explicit entry IDs, necessary linked
context, and relevant oversized source records. Such required records may exceed the soft budget
and legitimately make HyperAgent choose the API; never replace their content with a truncated
record to manufacture local admission. Broad/temporal requests and turns without an explicit ID or at least two matching content terms
retain the complete external view: this lexical selector must not pretend to understand their scope.
The technical router can use the API when that view is large. A `SURFACE_SCOPE` block and Core framing mark omissions:
absence from the supplied part is not evidence of absence from memory, and partial replies must
not claim a complete inventory. Selection changes no stored entry, permission, task activation,
request-box ingestion, Commander behavior or Committer authority. Core owns this relevance rule;
HyperAgent still owns only technical admission and engine selection.

The reviewed native choices become 40K/32K/16K/8K/4K. The installed Qwen3:8b GGUF and catalog
both declare 40,960. On this 16-GiB machine the existing weights/KV/headroom calculation permits
40,960 within its 80% physical-memory threshold, so 32K is no longer an artificial ceiling.
This does not enable 64K/128K beyond reviewed model/RAM evidence; larger windows cost memory and
may increase load/latency. Unknown models retain the conservative 4K rule. API-only and the
120-second interactive bound do not change.

Fail-first tests reproduce 182,592 context characters for a greeting with 120 unrelated records.
After selection, the same record fixture's memory-related blocks shrink from 182,532 characters
to 88 (including scope metadata). A separate bounded synthetic Core-ask -> router -> native
local probe reported 541 input / 68 output tokens, one local physical call, zero API calls,
23.73 generation tokens/s and 20.18 seconds including cold/context load. `/api/ps` confirmed
40,960 loaded context and 8,220,699,524 runtime-reported bytes. These are observed synthetic
figures, not a production benchmark, money-saving percentage or quality certification. The probe
used no production messages, Committer or app actions. The foreground reply's API avoidance does
not claim that separate request ingestion/Commander activity made no API calls.

Acceptance includes confirmation/greeting-plus-request negatives; relevant, explicit-ID, linked
and oversized-record cases; partial-view qualification; unchanged labels/deadline/memory; model/RAM
capacity checks; zero local calls at API-only; and full offline regression. Real model probes stay
outside tests and PR CI. Issue #1649 tracks the conversation token-cost reduction separately from
the broader #773 rollout.

## Amendment 2 — Meaningful local-first coverage and live state (#1672, 2026-10-27)

The owner clarified that local-first should handle most supported work, not just three small
stages. An observed session had 15 eligible asks, 7 local answers and 8 API answers (5 native
transient failures and 3 oversized views). Commander and owner intake together consumed about
71.1% of that session's raw input/output tokens yet bypassed local routing. Raw token share is
not a monetary savings percentage or a prediction of later workloads.

V3 admits `converse.reply`, `ingest.gate`, `ingest.extract`, `ingest.intake`, and `command.decide`.
At dial 0 an eligible local peer is attempted before one API backup. Dial 100 still prohibits
all local inference, including backup and shadow; disabled/missing-local configurations preserve
their existing path. Dial 1–99 remains conservative without admitted quality/cost profiles.
Attribution/burst, batch, trim, exit checks and Missions/Harness execution are not blanket-enabled.
A frozen repeated-claim attribution anchor still emitted a duplicate observation after the first
prompt/schema clarification. That failed class stays on the API; it is not counted as qualified
merely because the JSON parsed. Existing staged quality/profile requirements remain.

Core owns the 6,000 estimated-token soft views for decide and attribution/intake, equally for
API/local engines. Whole named/linked entries, open work and holders are packed uncapped and
protected during final exact-size fitting. A required record can exceed the soft budget and
legitimately require the API; no entry or attachment is truncated/deleted to manufacture a fit.
Profile entries retain their existing bounded share; partial views are framed as partial.
The intake ask's existing `JsonShape` now describes known verb argument structure, allowing the
existing shape repair/API backup to detect missing or mistyped bindings. Unknown applications
still reach isolated Core drop/report handling so valid neighbors are preserved. No private
entry-ID enumeration enters fixed schema material; no south/north ask shape or commit authority
changes. Schema legality is not a factual oracle: a well-formed false proposal can still pass.

The owner separately selected **300 seconds for a local-first background model ask without an
explicit caller budget/deadline**. `local_background_deadline_seconds` stores that optional
deployment policy (`null` uses the deployment default). It applies only at dial 0; explicit
caller limits remain binding, API-only retains its existing deployment limits, and interactive
arrival-to-answer remains 120 seconds. At 300 seconds the first local leg has 270 seconds,
with 25 for backup and 5 for finalization; the physical client receives that same bound rather
than silently imposing its old 120-second default. Waiting still consumes that bound.
The shared native slot gives waiting conversation the next free position before waiting
background work, FIFO within each class; it does not preempt an active call or reset a deadline.
Queued cancellation/API-only changes cannot cause late local egress. Native queue/inference
timeouts retain timeout classification and physical-send counts.

For the reviewed hybrid Qwen3 native adapter, `low`/`medium` map to `think=false`,
`high`/`xhigh` to `think=true`, and an absent effort leaves the runtime default. This is an
explicit Boolean approximation, not a claim that graded API effort and native reasoning are
equivalent. Core's requested budget/shape and API effort are retained. Official
[Ollama thinking controls](https://github.com/ollama/ollama/blob/main/docs/capabilities/thinking.mdx)
are model-dependent; this mapping is restricted to the existing Qwen3 binding family.
The initial medium/default Commander probe timed out at 90 seconds for an inert wake. The
selected 8B fast-mode anchors covered no work, facts, held work, asking before acting and an
external read-only query. They completed in roughly 16–58 seconds; these are small synthetic
feasibility/safety anchors, not a production quality certificate. A separate synthetic 46-entry
Core slice -> actual router -> native request admitted 32,642 estimated input tokens in a
40,960 window and reported 11,951 actual input / 203 output tokens, one local call, no API call,
and 96.19 seconds with the selected 300-second background policy. This is distinct from the
failed attribution anchors and from production traffic. No probe commits Core state or runs app
commands, and no real model runs inside tests or PR CI.

Diagnostics count unqualified Core asks as API work with `not-qualified`, instead of hiding
them outside the reported API share. Missions keep their own path and are not replayed or
miscounted as foreground routing. A historical skip is explicitly worded as historical; it
does not describe the latest successful ask. While settings are visible, local status/counts
refresh in place and a five-second non-generating model-list check updates reachability.
The poll never replaces the dial, credentials or a draft model selection. A local observation
failure does not mark a healthy API disconnected. Failed/cancelled inference keeps the last
valid native generation speed until the normal ten-minute expiry or binding change. No timing
is inferred from characters or injected into production counters.

The policy version changes to `local-first-core-v3`. Existing configurations retain their
values and require the existing supported preference-save migration; this owner's explicit
local-first and 300-second instructions authorize applying that save during installation.
Preserve the selected model, API credential, clearances, shadow switch and interactive limit.
Tests cover the expanded task cohort, API-only, Core isolation/required context, shape repair
and backup, priority/cancellation, bounds, live refresh/draft preservation and speed expiry.

## Amendment 3 — One switch replaces the participation dial (#773, 2026-10-28)

The owner removed the graded preference. Handoff §8.3.1 asks for a single **本地优先 / Local
first** switch and nothing else: no participation percentage, no strictness number, no 1–99
middle band and no slider. The switch is one persisted boolean (`routing.enabled`, the handoff's
proposed `use_local_model`), and the UI, the save route and HyperAgent read that one value.

| Switch | The dial position it replaces | Routing |
|---|---|---|
| on | the left end | Eligible asks try the selected local model first; only an explicit local failure (unavailable, timeout, transport error, invalid response) falls back to one API target, serially |
| off | the right end | API only: every ask goes to a permitted API engine; no local answer, fallback, shadow, scoring sample or generative warm-up; a failing API returns the API's own error rather than becoming a local call |

This supersedes §2's dial rows (Dial 100 / Dial 0 / Dial 1–99), §3a's quality profiles and every
sentence that lets a middle position route. The band is not kept in the background:
`RoutingUpdate` refuses `strictness` and `shadow` (`extra="forbid"`), so no client can put a tier
back, and the served settings carry no strictness for a card to read. Menu generation, Core's
deterministic search/lookup and local state reads are unaffected by the switch; they are not
local inference.

Migration (handoff §8.3.2) is by intent, not by copying the old flag through. A file carrying
today's policy version keeps its saved switch, even beside an old field. An older file maps:
routing disabled, or the API-only right end, become off; the local-first left end and every old
middle position become on. A file with no saved position — a fresh install — is off, and the
owner's own choice turns it on. Old scoring and parallel-comparison enables are forced off on
*every* read, whatever the version, and a save writes that block off; they never migrate as
working features. The policy version is `local-first-switch-v4`.

The fixed 25-second API fallback goes: handoff §8.3.3 forbids turning one engine's elapsed time
into the other engine's deadline. A local attempt keeps the owner's 120-second interactive bound
and the 300-second background policy above; when it fails, the API fallback takes the caller's own
remaining budget, and the local stage cannot shorten it. Explicit business deadlines, caller
budgets, owner cancellation and the send-time clearance re-check still bind. This paragraph
recorded the decision; the router's slice arithmetic changed in its own PR rather than silently
inside this one (Amendment 4), and until that PR landed `BACKUP_SLICE_SECONDS` still capped the
API leg and A29 stayed blocked.

Local/API parallel comparison is cancelled in both states (handoff §8.3.4): no shadow pair, no
dual-run sampling, no quality profile decides admission, and no model scores another model's
answer. This supersedes Amendment 2's "preserve the … shadow switch": the block is still written
back as off so an old file cannot revive it, which is not preserving it. Token, cost, speed, memory/CPU and error counts remain displayable observations, and
reading them generates nothing. The admission checks themselves — task support, labels and
clearance, media, window capacity and the existing bounded shape repair — stay exactly as they
were, and a local answer still passes Core's own rules and action checks.

## Amendment 4 — the local wait is the owner's figure, and the API is not sliced (§8.3.3, 2026-10-29)

Amendment 3 deferred one mechanical change to its own PR: the router's slice arithmetic. It has
landed, and it deletes the arithmetic rather than tuning it. Handoff §8.3.3 is explicit that the API
must not be given a fixed 25-second fallback, that an extra fixed reply cap must not be added, and
that the time the local stage spent is not a reason the API has to finish inside 120 or 300 seconds.

The mechanism that made the old split look necessary was the runtime's own stamp: one absolute
`deadline` (arrival + 120 s) on `UserMessageTrigger`, inherited by every ask of the reply, so the
router could only divide a single number between two legs. That stamp is gone. `deadline` now means
what a caller's business deadline means — a dispatch's run deadline, an explicit budget — and a
converse turn carries `None`. Two separate figures replace it:

| Leg | What bounds it | Default |
|---|---|---|
| local, interactive | `RoutingSettings.interactive_deadline_seconds`, less the 5 s finalization reserve, clamped by the caller's `budget.max_seconds` and deadline | 120 s |
| local, background | `RoutingSettings.local_background_deadline_seconds`, else 300 s, clamped the same way | 300 s |
| API | the caller's own `deadline` if it set one, else the engine's own allowance — never a leftover and never a fixed slice | engine default |

`local_wait(request, settings)` and `attempt_window(seconds)` (``hyper_agent/adapters/agents/local_router.py``)
are the two places this is computed; `_bounded` still takes the sooner of a slice and the caller's
instant, so a real business deadline binds both legs and a spent one starts no send at all. What
§8.3.3 keeps is exactly the list it names: an explicit business deadline, an explicit caller budget,
owner cancellation, and the send-time clearance re-check. A29's two halves are pinned separately:
`test_a_reply_is_not_cut_at_the_old_fixed_total` (a 175 s reply with no caller deadline, no
artificial total) and `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` (the cancel ends
the wait and publishes nothing).
