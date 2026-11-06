## PPMA scenario reservoir (Issue #1285)

**2026-10-29 policy update (#2038):** ADR-0021 Amendment 20 and the spec §17 require
independent capability coverage, usable weekly rollback and best-verified historical metric
bounds. M4 mechanisms (#2039/#2040/#2052–#2054) and M6 scenario content
(#2041–#2051/#2055/#2061) deliver that target; the observations/legacy boundaries below do
not yet establish full cadence assurance. No YAML schema or gate is changed by this documentation.

The checked-in `scenario.yaml` and `cases/<slug>/case.yaml` files are the canonical, reviewed
inventory. The generated GitHub index is a view, not a separate authority.

```
python -m tests.scenarios check
python -m tests.scenarios index
```

`make check` runs the first command offline. It rejects schema typos, duplicate or unsafe IDs,
missing referenced files, empty pass predicates, invalid platform/backend/tier values, missing
coverage floors, unreasoned retirement/quarantine and the nightly cap including retry reserve.
Changing a semantic case field or the bytes of a declared fixture changes `case_hash`. Editing
titles and lifecycle labels does not. Cases refer only to committed **synthetic** data: never add
real user mail, calendars, health records, auth tokens, provider transcripts or private cassettes.
The offline validator also checks that an `entrypoint` names an existing repository-local Python
file and a statically declared function selector (`path/to/file.py::run` or
`path/to/file.py::Class::run`); it parses syntax but never imports or runs that function.
Two sibling cases that differ only by ID, title, tier, budget, a claimed `differs_by` label, or
renamed identical fixture bytes are rejected as duplicates. The public `case_hash` still includes
stable identity and fixture paths for run evidence.

**Backends and the fake row (spec §7.1, §11.1, owner decision D7).** `backends` takes `any`,
`openai-compat`, `claude-code`, `jiuwenswarm` and `fake`. `any` means any *live* backend and never
matches `fake`. A case whose only backend is `fake` runs in the separate deterministic nightly
job: it leaves the live call/minute sums. Nightly-tier fake-only cases are checked instead
against `NIGHTLY_FAKE_MINUTE_BUDGET` (`(effective r + 1) * budget.minutes` per nightly-tier case,
where `r` is 3 only for a validly bound performance pack and 1 otherwise); weekly and biweekly fake cases
are not summed, since their jobs have their own timeouts. A nightly or weekly floor is met only by
a case that lists `linux` and either a live-row backend (`any`, `openai-compat`) or only `fake`.

**Nightly impact selection (#2095).** `impact.yaml` maps repository path globs to scenario and
case IDs; `check` rejects an unknown ID and a non-retired scenario no entry names. `run --impact`
(nightly only) always keeps the protected core — every case with `anchor: true`, every case of a
nightly-floor scenario and every deterministic `fake` case — adds whatever the changed paths name,
and samples 25% of the rest from the candidate SHA. A 10% shadow sample of the live cases left out
runs once, never counts toward the verdict, and a failure files or comments on one `source/nightly`
`Selection missed (...)` issue. An unusable mapping, or a changed path no entry matches, selects
every applicable case instead of a smaller set; weekly and biweekly run everything. Reproduce a
night's plan offline with
`python -m scripts.ci_scenario_select --candidate-sha <sha> --changed-paths-file changed.txt`.
Add `anchor: true` only to a case the nightly must never drop: it is selection metadata and does
not change `case_hash`.

**Shaped steps and predicates** (`tests/scenarios/shapes.py`; the runner, #1284, executes them):

| Kind | Shape | Meaning |
|---|---|---|
| step `restart` | `true` or `{signal: term\|kill}` | stop and start the server on the same data directory; `kill` is a crash |
| step `engine` | `{set: <kind>\|dead_url\|restore}` | switch the main engine (`openai`, `claude-code`, `codex`, `opencode`, `jiuwenswarm`, `fake`), break it, or put the saved one back |
| step `sync` | `true` | run one connector sync against the case's stub upstream — the webhook notification's offline equivalent (#2050) |
| step `perturb` | `<name>` | one registered stub/vault mutation between syncs on a connector row — an expired cursor, a late upstream edit, an on-disk rename (#2050) |
| step `flow` | `{label, target, level: full\|limited\|deny\|ask}` | the owner's clearance on one label/target pair (`PUT /v0/spaces/me/flow/clearances/...`, ADR-0033 decision 9) — the safety anchors hold, deny, limit and clear a real pair (#2042) |
| step `wait` | `settled`, `{seconds: n}` or `{until: <predicate>, seconds?: n}` | settle barrier, wall wait, or poll one predicate until it holds |
| step `answer` | `{match: <substring>, option: <n>}` or `{match: <substring>, dismiss: true}` | close one specific pending feed question through `POST /_local/feed/{id}/answer` or `/dismiss` instead of the `inbox_user` default (#2040) |
| step `parallel` | `[<step>, …]` of `event`/`request`/`answer` | post the listed steps at once, each through its own route (#2040) |
| predicate `status` | `{path: a.b.c, value: <scalar\|null\|~regex>}` | a dotted path into `/_local/status` |
| predicate `artifact` | `{pattern: <regex>, files?: <glob>, count?: n}` | grep of the run's artifacts; `count: 0` is a `no_secrets`-style check |
| predicate `upstream` | `{calls: {method?, path?}, count?}` or `{events: {where?}, count?}` | the stub upstream a connector case ran against: counted provider calls, or stored records matched by field values (#2050) |
| predicate `order` | `{before: <ledger predicate>, after: <ledger predicate>}` | a ledger row matching `before` strictly precedes one matching `after` (#2040) |

Nested `absent` and `order` predicates get the same shape checks.

Each initial seed is deliberately marked `implementation: documented`, despite linking the existing
test assets it was inspired by with `source_tests`. The links establish a reproducible starting
point, **not** that an end-to-end scenario has run. A reviewer must provide a real `entrypoint`,
declarative setup and executable steps before changing implementation to `automated` or `in-suite`;
the runtime runner and artifact evidence are subsequent #1285 work. Until then every seed is
**NOT_RUN**, never PASS or green release evidence. No paid provider calls or CI release gate are
activated by this foundation. Any case run must bind to the exact candidate SHA, case hash, agent,
model, backend, platform and fixture revisions and fail closed on missing evidence (#1286/#1287).

To add a case, create a stable slug directory rather than a numbered file; give it `probation`
status, different `differs_by`, and semantic predicates. Keep the original case with `retired_reason`
if it is superseded. Use `check` and review the index diff. The weekly promotion and quarantined
vote behavior belong to #1286/#1284. Manual `case.md`/sign-off and distillation belong to #1291 —
a distilled draft arrives `automated` with the `fake_entrypoint` rehearsal as its entrypoint, which
is executable and inert (never live evidence); headless GUI execution belongs to #1293; the
feature-PR gate belongs to #1292, in report-only mode
until #1283 approves the policy. Existing `make soak`, `make live`, and their strict proofs stay on.

The pinned, never-closing scenario index is **Issue #1370**; generate its contents from
`index` on a known main SHA. Never close it with PR body, title or commit-message keywords.
#1285 is the completed implementation issue, **not** the permanent index. PR hygiene
hard-fails closing #1370 from day one and reports feature-case declarations as warnings
until the owner decides #1283 D2.

`invariants.py` holds the twelve hard invariants the owner added to `default` (spec §8.1, §13 D9;
#1490) as pure functions of one case run's `Observation` (ledger, feed, status, log, and optionally
the end-of-run state, the manifests and the artifact directory). Each cites the Core rule it
guards. They are report-only until the date in `REPORT_ONLY`: a failure is recorded and shown but
does not fail the case. Renewing or removing an entry is a PR. `events_decided` shares its ledger
reads with the soak (`tests/soak/ledger.py`).

The runner calls `invariants.check` on every attempt whose entrypoint wrote the spec §7.3 evidence
(`ledger.json`, `feed.json`, `status.json`, `log.txt`) in its attempt directory. Each result is
recorded in that attempt's `d9_invariants` entry as `Result.render()`. That entry is `VERIFIED`,
`FAILED` (a failure past its report-only window) or `NOT_VERIFIED`; a `FAILED` attempt fails the
case with `hard invariant failed: <name>` even when every declared step and predicate passed, and
the row is marked `hard_invariant_failed` so a counted case carrying one is never counted as a
pass (§13). On the nightly bar that stops further paid attempts; on the Weekly rate bar it costs
its own repeat and shows up in the reported rate. An attempt without that evidence stays `NOT_VERIFIED` —
never scored as an empty pass — and the run-level `d9_invariants` is `VERIFIED` only when every
planned attempt ran and every one was `VERIFIED`, so a hard failure can never leave the run
looking D9-clean. Two entrypoints write that evidence. `live_entrypoint.py` (below) does so for
the declarative live-row cases. `link_entrypoint.py` (#1785, `linking-native-app/native-sender`)
links `tests.native_app` into a fresh PPMA by `POST /_local/apps`, sends the App's own note
through the link, and reads the engine's call count from `/_local/status`'s `inference.cap` (no
readable count, or no evidence: the receipt omits `calls_used` and the attempt stays BLOCKED).
The other entrypoints write no D9 evidence yet; no run authorizes a rollback checkpoint, Weekly
PASS or stable release.

## The generic live entrypoint (#1785)

`live_entrypoint.py::run_case` runs a declarative case on a live row (`openai-compat`; the fake
row runs the fake agent). It builds the default path on a fresh data directory with the row's
agent and the case's `budget.calls` as the engine's call cap, plays `request`
(`POST /_local/requests`), `event` (from a `setup.apps` stand-in; an event may pin its envelope
`id` and `occurred_at` to prove idempotency and time integrity, #2047 — a malformed pin is
refused before any build), `import` (the case's checked-in
fixtures, `POST /_local/imports`), `flow` (the owner's clearance on one label/target pair,
#2042), `answer: {match, option | dismiss}` (closes the pending feed
question whose title contains `match` through `POST /_local/feed/{id}/answer` or `/dismiss`, #2040),
`parallel: [<event/request/answer>, …]` (posted at once), the bounded `wait` forms — `{seconds: n}`
and `{until: <ledger|feed predicate>, seconds?: n}` polling the ledger and feed routes — and
`wait: settled`, and evaluates `ledger`, `feed` and `order` predicates (spec §8.2; `order` reads
ledger cursor order: a `before` match strictly precedes an `after` one). Stand-ins, the inbox user
(`first_option`, `dismiss`, `silent`) and the
settle barrier with its stall watch are the soak's (`tests/soak/apps.py`, `driver.Night`), shared,
not copied. A stand-in's manifest declaration may pin what the generic manifest leaves open: an
event's `sensitivity` label, a tool's `effect`/`reversible`/`requires_confirmation` flags and its
`carries` argument hints (the `x-ppma-carries` schema marks a `limited` clearance removes). On
the fake row only, `setup.script` selects one reviewed scripted agent from
`safety_scripts.py` — fixed decision behaviour lifted from a named pytest grid — so the safety
scenarios (#2042) drive the real command/confirmation boundary deterministically at zero calls;
a script on a live row is refused before any build. `budget.minutes` bounds the steps, keeping `RESERVE_SECONDS` for the evidence: each
attempt writes `ledger.json`, `feed.json`, `status.json`, `log.txt`, `manifests.json`,
`apps.json` and, when its server answered the read, the flow policy it published as
`flow.json` (spec §7.3; `flow_policy` is decided only with it). An unsupported step, predicate or
setup key, a row it cannot build, or an attempt
whose four required files are missing returns `{"blocked": reason}` — plus `"calls_used": 0`
where it declined before playing the case — which the runner records as `BLOCKED`; a call the
case's own `budget.calls` refused fails the sample and its rate slot (`declared call budget
exhausted`) without failing a hard invariant, while an attempt that reports *more* calls than that
cap does fail `within_cap` (the cap was not enforced). Offline tests:
`test_live_entrypoint.py`; its one `@pytest.mark.live` smoke runs `core-confidence/clear-command`
by hand.

## The runtime recovery entrypoint (#2048)

`runtime_entrypoint.py::run_case` runs a declarative outage, delivery or crash-recovery case on
the offline runtime row: the default path built on a fresh data directory over real SQLite with
the *configured* engine seam (`agent="configured"`, a settings file, an in-memory secret store,
exactly as `tests/api/test_engine_outage_recovery.py` sets it up). Its steps are `event`
(pinned `id`/`occurred_at` validated before any build, #2047), `request`
(`POST /_local/requests`), `engine: {set: fake|dead_url|restore}` through the real
`PUT /_local/engines/main` route and EngineManager (hot swap, no restart), `restart: true` /
`{signal: term}` (graceful) / `{signal: kill}` (the loop is abandoned with the lifespan open, so
no shutdown runs and in-flight asks die with it — each server generation runs on its own event
loop, like a real process), and the shared `wait` forms. Faults inject at the checked-in offline
engine seam only: the entrypoint patches `EngineManager._build` (restored afterwards) to map two
loopback stub URLs to a scripted agent that answers what the runtime asks, refuses its first
`setup.engine_faults.transient` asks with a transient 429-style failure (HyperAgent's one
bounded retry level, ADR-0028 §6), or hangs the first `hang_on` ask until its loop dies. Above
the seam — routing, the call policy, the breaker, the lanes, the park loop (#679), the ingestor
and the Committer — is the product's own. The seam's physical call counts and `hang_started`
signal appear under `engine_faults` in the attempt's status evidence, so cases can bound retries
and wait for the exact crash window rather than a timing guess. Because the diagnostic tap is
per-process memory, the attempt merges every generation's ledger using per-generation occurrence
counts: repeated snapshots dedupe, while genuine duplicate decisions and effects remain visible.
Only the `fake` row is admitted (`calls_used` is always 0); each attempt writes the four required
files from the final generation plus `flow.json` when the flow route answered, with ERROR records
as `error:` lines in `log.txt`. Restarts and finalization are bounded and return a receipt on
failure. A case it cannot execute faithfully (an unsupported step, predicate, setup key or engine
move, a malformed pin) is refused before anything is built. The weekly cases `runtime-engine-outage` and
`runtime-delivery-recovery` (fake backends, zero calls) run in the cadence fake stage through the
generic runner; offline tests: `test_runtime_entrypoint.py`.

## The connector entrypoint (#2050)

`connector_entrypoint.py::run_case` runs a connector edge case through the real connector code
with zero model calls (#2050, the weekly M6 connector slice). One attempt serves a fresh
strict-auth PPMA on loopback (the fake engine) plus the real connector in-process against its
checked-in stub upstream (the `FakeCalendar`/`FakeGmail`/`FakeFeishu` conformance fakes, the
outlook `FakeGraph`, the anki `FakeAnki`, the code `FakeGitHub`, a synthetic throwaway vault
for obsidian) — transport-injected, no provider credential or network. Connectors whose tools
ask the owner (code claims, anki writes, feishu sends) are linked by address instead of
token-provisioned: the wiring serves the connector's own pairing routes on a second loopback
port in the attempt's loop, the discovery file stays inside the attempt's `PPMA_NATIVE_DIR`,
and the owner links through `POST /_local/apps` exactly as the GUI does; the pairing's
confirmation port then carries the owner's feed answer back to the app (#1650). The case's one `request` step makes the scripted fake engine issue
exactly one `gcal.add_block`; a `sync` step is the upstream webhook's offline equivalent.
Admission is narrow and refuses everything else before any build: `setup.connector`
names one of the seven connectors with an optional `grant` (`valid`, or `revoked` — a provider
that answers `401`, asked twice by GoogleHTTP's one refresh), an `issue` list naming the
registered command templates the scripted engine issues on the case's successive `request`
steps, a `fault` naming one registered fixture fault, and `writes: true` where the connector
has a write-enabled manifest variant. Steps are `request`, `answer` (a feed question or, on
the linked row, an app confirmation), `wait: settled`, `sync: true`, `restart: true` (the
connector-runtime rebuild on its durable store — the crash-recovery rehearsal) and
`perturb: <name>` (one registered stub/vault mutation between syncs: an expired history
cursor, a late upstream edit, an on-disk rename or delete, a stale per-deck cursor).
Predicates are `ledger`/`feed`/`upstream`/`artifact`: `upstream` counts the stub upstream's
provider calls or matches its stored records, so a case proves an effect landed — or that a
refused write left none — and `artifact` greps the attempt directory for leaks such as the
fake upstream's token. The weekly rows live in three scenarios: `connector-calendar`
(conflict/freebusy recheck, per-target write scope, the verified add and the revoked grant),
`connector-mail-and-code` (gmail read-only cursors, outlook import/resync, code claim/release
and the competing-owner race) and `connector-confirmed-writes` (obsidian create/rename/delete
with on-disk verification, anki per-deck cursors and confirmed writes, feishu send
confirmation, provider-uuid dedup and restart-after-ambiguous-send reconciliation). The four §7.3 files plus `manifests.json`, `flow.json` and the `upstream.json` snapshot
are written before predicates are evaluated; unreadable or unwritable evidence returns the
declined form (BLOCKED). Offline tests: `test_connector_entrypoint.py`.

## The connector-smoke entrypoint (#2045)

`connector_smoke_entrypoint.py::run_case` generalizes the #2050 pattern into one required-row
nightly smoke per supported connector (#2045). One attempt serves a fresh strict-auth PPMA on
loopback (the fake engine, zero model calls) and runs the real connector in-process against
the connector's own checked-in stub upstream: gcal/gmail against the conformance fakes, anki
against `connectors/anki/tests/fake_anki.py`, obsidian against a synthetic temp vault, feishu
against `fake_feishu`, outlook against the FakeGraph in its `test_graph.py`, code against the
FakeGitHub in its `conftest.py`. Sense rows (`sync` steps only) seed one synthetic upstream
change and assert exactly one event across two syncs — the cursor dedupes; effect rows
(outlook, code) script one command below the calibrated-confidence auto-execute threshold and
assert the executed outcome against the actual upstream write. The `gmail` row with
`grant: revoked` inverts its `sync` step: the step passes only when the connector's SDK
refuses the provider's `401`, and the predicates prove the provider was asked while nothing
landed — token revocation observed through the real SDK/PPMA boundary. EventKit is macOS-only
and honestly outside the Linux row: it keeps an optional Mac manual checklist
(`eventkit-macos-manual`), never a faked row. Every `upstream.json` carries
`"synthetic": true`, so a receipt is never presentable as external-provider E2E; link/unlink
stays with the tier-1 `make conformance-linking` gate and the `linking-native-app` scenario,
cited in cases' `source_tests`. Offline tests: `test_connector_smoke_entrypoint.py`.

## The benchmark entrypoint (#2061)

`benchmark_entrypoint.py::run_case` runs the M6 sustained-load row
(`performance-task-pack/sustained-request-load`) against the real product
server on the live weekly row. It plays the case's declarative seed steps with
the live entrypoint's machinery, then issues the `setup.load` burst — the
pinned question, `requests` wide at `concurrency`, with `resource_samples`
Linux `/proc` samples of the server process across the burst — and writes
`load-report.json` into the attempt's evidence: per-request latencies reduced
to mean/p50/p95 (nearest-rank, no interpolation), throughput, queue delay,
signed RSS growth and the median interval idle-CPU fraction. Admission refuses
before any build, zero spend: fewer than 20 requests (three timings alone do
not establish a tail percentile, spec §17.3), concurrency or sample bounds
outside their ranges, any non-Linux platform (the resource sampler is honestly
Linux-only), or any setup/step shape it cannot execute. The tail/resource
metrics are deliberately NOT in the #2052 measurement vocabulary: they stay in
the attempt artifact, explicitly NO_BASELINE at the payload layer, while the
four observed counters feed the trusted join like every other case. Offline
rehearsals: `test_benchmark_entrypoint.py` (fake engine, zero calls).

## Weekly execution adapter (#1284; report-only)

The `run` CLI now accepts the pinned Nightly SHA in `CANDIDATE_SHA` and the
`--tier weekly --agent … --agent-model … --backend … --platform …
--max-calls N --out DIR` arguments from `cadence-evidence.yml`. It loads
the checked-in scenario manifest and writes a redacted `scenario-execution.json`
with exact case hashes and a cumulative call ceiling. The current documented
seeds **block before executing any entrypoint or spending model calls**.
The command exits nonzero and reports `BLOCKED`; it never grants release
authorization.

A future case marked `automated` or `in-suite` must have a reviewed
`entrypoint` of the form `path/to/file.py::function`. The bounded child
calls `function(case_dict, context_dict)` and expects exactly
`{"steps": [bool, …], "predicates": [bool, …],
"hard_invariants": bool, "calls_used": int}`, optionally with an allowlisted `failure_code`
(`step_failed`, `settle_incomplete`, `driver_problem`, `model_call_refused`,
`call_cap_exceeded`); `model_call_refused` may accompany passing hard invariants, because the
case's own budget ending a run is a failed sample, not a §7.2 breach (#1284). Or the declined form
`{"blocked": <one printable line, ≤ 200 chars>}` with an optional `"calls_used"` when the
entrypoint really knows what it spent: the runner records `BLOCKED` with the validated reason and
that spend, and an omitted count stays unaccounted (#1284). A reason that matches a secret shape
(tests/scenarios/invariants.py's `SECRET_SHAPES`) or carries a value the runner handed this
attempt's child — either provider key, the base URL it was pointed at, or the URL's
parsed query/userinfo credential values (including percent-encoded forms) — is never
republished: the row says `reason withheld: secret-shaped text` and still records the
spend. Credential-named query parameters (e.g. `api_key`, `access_token`,
`signature`, `subscription-key`, `x-functions-key`), long token-shaped
`code` values, bare query tokens (including Base64-padded and unpadded
spellings), userinfo passwords, and strongly token-shaped username-only
userinfo (including JWTs and long single-case hex/base32 keys) become D9
needles. Ordinary routing/version/model query values, short `code`
configuration, empty routing flags, and descriptive basic-auth usernames
(including mixed-case service names) are not secret needles merely because
they appear in the URL. Named padded credentials are screened both with
and without Base64 padding. Unknown named query parameters with padded
values are not confused with nameless tokens.
Ambiguous long userinfo/query tokens are recognized conservatively; unknown short
query configuration is not classified as a secret by length alone. Configured, decoded, canonical and lower-case
percent-escape spellings of credential values are screened. The complete URL remains
a declined-reason needle, and token-shaped leaks have an independent D9 screen.
An endpoint with an ambiguous short **credential** value or malformed URL is
refused before the child starts.
This is local fail-closed evidence screening, not authorization to upload raw attempt
directories or claim an authenticated regression baseline (#1284 F1/F2, #1915 F1/F2).
A receipt outside that form is refused as `incomplete or over-budget
executable evidence` followed by the first check that failed — a field name, one of our counts,
or one of the case's declared numbers, never the child's text or field names — so a BLOCKED row
in the weekly artifact names its own cause. Each boolean corresponds to
one declared manifest step/predicate. The child cannot print raw prompts or
transcripts into the redacted report. A successful local assertion is only
`OBSERVED_PASS`: it is **not** trusted physical-request accounting, a
verified Actions artifact, or a Weekly PASS. On the weekly and biweekly tiers
the current run decides every planned repeat and reports its legacy D4 aggregate
in `case_verdicts` (two of three repeats per case), `counted_cases`,
`counted_passes`, `pass_rate` and `pass_rate_warning`; it exits **0** when every
planned slot was decided and at least one counted case passed, or when the lane
has no counted case at all (it runs, but can never authorize a checkpoint). A
lane whose counted cases all failed exits nonzero with `no counted case passed`.
The accepted §17 policy supersedes that aggregate: required behaviours,
deterministic edges, equivalent variants of a required behaviour, required
rows/sign-offs and calibrated metrics gate, while ordinary non-required
stochastic cases are diagnostic on both the weekly and biweekly. The nightly
tier keeps its all-green bar: every selected case must return a validated
`OBSERVED_PASS`, and a failure stops the remaining paid attempts.

The policy reserve is `(effective r + 1) * budget.calls`/`minutes` per nightly case: `r` is 1
for an ordinary case and 3 only for a validly bound performance pack, and the single soft retry
is per case, recorded on the failing repeat, not per repeat (spec §11.1, §17.3). Repeat-aware
admission is implemented in the offline validator — #2039's `load_reservoir` reserves
`(r + 1) × budget` and `check` rejects a pack that does not fit — and the nightly lane also
applies it to its pre-run reservation. The nightly lane today reserves spec §7.2's
single retry per case before any child starts, and spends it only when an attempt failed **only**
on declared predicates: the retry is recorded as `retry: 1` on the same `repeat`, the second
attempt decides, and both attempts stay in `cases` (with `retried_attempts`
counting them) so a retry cannot conceal the failure it answered. Its calls/minutes stay in
budget and cost accounting, and a retried case or repeat cannot seed a performance cohort. A
declared step, declared hard assertion, D9 hard invariant, timeout, cleanup or
missing-evidence failure is never retried; weekly and biweekly repeats are
independent samples, not retries. The JSON report remains `BLOCKED` and both
promotion fields remain `NOT_AUTHORIZED` regardless of exit status.

The receipt includes hashed agent/model identity, per-case validated
`calls_used` and aggregate `observed_calls_used` (observations, **not**
authenticated provider usage). Attempt artifacts live under
`--out cases/v2/<run-id>/attempt-NNNN/`; the receipt records `evidence_root`
and each attempt's `evidence_path`, and no uploader should glob `cases/**`.
A fresh run id per invocation keeps a failed attempt's evidence for audit
without blocking a retry, while an exact run-root collision and the older
unversioned `cases/<scenario>/<case>` layout fail closed before any child
starts. Scenario children receive only explicitly
allowlisted runtime/model configuration; unrelated CI tokens and cloud
credentials are not inherited. To keep the reviewed worker importable with
`PYTHONSAFEPATH=1`, the child receives an explicit `PYTHONPATH` pinned to
the candidate source root; the self-hosted runner's ambient `PYTHONPATH`
is never inherited. A real subprocess regression checks this isolation on
the test machine. A timed-out child is terminated with bounded
process-group cleanup, while a successfully reaped worker is never signaled.
The suite remains promotion-BLOCKED until authenticated evidence, real
scenarios, and #1283 policy are in place.

The `run --root` option selects the requested scenario directory within the SHA-pinned
repository; an external directory is refused instead of silently loading the default.
The sanitized worker forwards `PPMA_AGENT_MODEL` along with `PPMA_LLM_MODEL`.
If process-group termination fails, direct worker termination and bounded reap are
attempted, but the observation remains FAIL because descendants may survive.

### Stable clean install (#1785)

`install-clean/linux-stable` runs `install_entrypoint.py::run_case`: the current stable release's
own `scripts/install.sh`, into a fresh `HOME`, then the `ppma` its `desktop.json` names, started on
a fresh data directory with the fake agent (zero model calls) through `scripts/ci_upgrade.py`'s
`Server`. The child has no GitHub token, so `cadence-evidence.yml`'s `stable` step resolves the
newest `ppma-vX.Y.0` with `PPMA_CHANNEL=stable sh scripts/install.sh --print-ref` (not the runner's default nightly channel) and fetches its API tarball with the job token,
plus the checksum-verified Electron zip; the runner forwards only the directory
(`PPMA_SCENARIO_STABLE_RELEASE`). The entrypoint hands that tree to its installer through the
installer's own hand-over, so `desktop.json` must record `channel: stable` and the tag. No
pre-fetch, or one without `release.json`, is BLOCKED; a failed install fails the step and a
`ppma` that does not start fails the predicate. When the installed server answers
`GET /v0/spaces/me/flow` (ADR-0033), that policy is written as `flow.json` beside the four §7.3
files — optional evidence, so a stable release that predates the route records no policy and
`flow_policy` stays unverified rather than failing the install (#1287). `link_entrypoint.py`
reads the same route from its own PPMA and writes it the same way. How long the installer may run
is the case's own `budget.minutes` less what the start and the evidence need, never a fixed
constant: a cold `uv tool install` of PPMA's dependency tree is minutes of download, and the old
240 s window expired under it on the gate box — three repeats at 240.29 s with 1.35 s of CPU,
which read as a failed installer (#1284).

### Weekly candidate upgrade and rollback drill (#2049)

`install-clean/linux-upgrade` and `install-clean/linux-rollback` run
`install_entrypoint.py::run_upgrade_case`: the same pre-fetched previous stable is installed into
a fresh `HOME`, populated through the installed server's HTTP API and its own storage adapter
(events in two spaces, a synthetic app credential, an unfinished import as pending work,
unknown/pending/settled/unsent monetary obligations, an import, and a settings marker in
`desktop.json`), and given an automatic checkpoint backup. The checkpoint is copied to a private
path before the candidate starts, so later backup rotation cannot change the rollback input. Only
non-secret export counts and synthetic balances are compared; tokens never enter evidence. Then the
candidate — the entrypoint's own tree, pinned by the lane to `CANDIDATE_SHA`, handed over as
`channel: nightly` with the commit in `PPMA_SCENARIO_CANDIDATE_SHA` — is installed over the same
home by the candidate's own `scripts/install.sh`. The trusted lane resolves that SHA's exact build
version with its GitHub credential and forwards only `PPMA_SCENARIO_CANDIDATE_VERSION`; the child
needs no token when the tarball installer can record only a `+unknown` floor. The upgrade case
stops there: the migrated
candidate must hold every seeded space and record new work, and its version must strictly
supersede the stable (an old stable re-installing cannot substitute). The rollback case then
stops the candidate, reinstalls the previous stable into an isolated rollback home, and refuses
the restore before it starts on a checkpoint that is corrupt, names a newer backup format or
storage schema than the rollback binary reads, or was made by a different PPMA version. A passing
rollback writes `rollback.json` beside the §7.3 files: the checkpoint, version/backup/schema
digests, the recovery point, the exact row the rollback is supported on and the recovery
instructions, with post-backup changes and untested platforms outside the promise. Missing or
failed §7.3 evidence reads fail the case rather than becoming NOT_VERIFIED beside an OBSERVED_PASS;
a rollback attempt never inherits the candidate's evidence files. Each case has a 20-minute
attempt budget, so the runner's three repeats of both cases take at most 120 of the Weekly job's
360 minutes, leaving 240 for other scenarios and soak/live. Within an attempt, each remaining
install gets a fair share of the deadline and all three homes share one uv cache, so the rollback
install is not a second cold download. Restore, schema, evidence, and money probes use the same
remaining deadline. The physical
Linux drill runs on the trusted-main Weekly lane only; until its receipt exists both cases stay
probation and the lane stays report-only. Offline rehearsals and every refusal path run on a
stateful loopback stub in `test_upgrade_entrypoint.py`, and the release-time `scripts/ci_upgrade.py`
test gained the same rollback phase (with the same pure refusals, unit-tested in
`tests/ci/test_ci_upgrade.py`).

### Missions cadence bridge (#1477, #1492 J/L)

The generic `run` command now exists; newer main also supplies a zero-call fake row.
Missions retains an explicit in-suite cadence bridge while full-reservoir coverage is incomplete:
`python -m tests.scenarios.missions_run --tier nightly --backend fake --output <new-directory>`.
It selects the checked-in entrypoints, runs real test setup/steps, then checks every `missions:
{path: ..., value: ...}` predicate against `missions.json` exported from actual committed-state
reads in the entrypoint. This source is separate from `/_local/status`; a missing key never
matches null. No observation, zero collected tests, skips, errors, timeouts or false predicates
can count as PASS. The generic adapter can adopt this same source later. The manifests also expose `missions_run.py::run(case, context)` receipts compatible with the
generic worker, with the actual pytest selector in `setup.pytest_entrypoint`; when the runner gives
the attempt a directory, the entrypoint's own `missions.json`, `junit.xml` and `pytest.log` are
written there, so the attempt's assertions stay auditable against its evidence instead of a bare
verdict (#2040). The output is diagnostic
case-hash/SHA evidence, not an imported release attestation or a probation-promotion vote.

`nightly.yml` calls the fake row with `PPMA_MISSIONS=on`, and a failed row fails the night.
`cadence-evidence.yml` separately schedules the real weekly dispatch-with-review entrypoint
on the authenticated green Nightly candidate SHA.
The latter calls the real engine only for `mission.run`; Core dispatch/review is deterministic.
It is not north-star acceptance. PR `make check` never selects that `live` test.

Fake Missions entrypoints accept the generic runner's `max_calls: 0` and return `calls_used: 0`.
The manifest's positive call budget is a live reservation, not a minimum charge for an offline
fake run. Real-engine entrypoints still reject a ceiling below their declared budget. Regression
coverage exercises both contracts so an older branch runner passing `1` cannot hide an incompatibility
with main's zero-call merge candidate (#1477).
