# Internal profiling — overhead benchmark (#1530 §14)

- Status: **measured; the performance gate did not pass** on the machine it was run on (§6). The
  structural and sustained gates passed. No low-overhead claim is made.
- Owner: Runtime (host wiring), measured by `scripts/profile_benchmark.py`
- Gate source: `2026-10-27_PPMA_Issue1530_内部Profiler_设计交接文档.md` §14.1–§14.2
- Feature under test: [`internal-profiling.md`](internal-profiling.md)

This document is the record the design doc demands: the method, the raw data location, and the
numbers, pass or fail, with the deltas and the noise band. §14 is a gate to be **measured**, not a
claim to be repeated. Nothing here is a performance promise.

The short version: on three runs of the same code and command, the structural gates passed every
time (OFF emits nothing, starts no thread, schedules no task) and so did the 60 s sustained run
(zero drops, empty queue at the end). The latency gate did not pass — 7, 6 and 5 of its 8 lines
passed respectively — because the measuring machine carried a load average of 5–8.6 and its
round-to-round spread reached 36–49× the gate's allowance. The gate was **not** widened. What the
data does support is narrower and is stated in §6.8: the OFF path is free within measurement
resolution, and collection costs a few hundred microseconds of CPU per traced root.

## 1. What is compared

Three configurations over the **same final code** and the **same offline fake workload**. They
differ in exactly one thing: which `Profiler` the composition root injects.

| Arm | Profiler injected | Writer | What it proves |
|---|---|---|---|
| **A** | `NO_PROFILING` — the stateless `NULL_PROFILER` handed in directly | none | the bare baseline: no profiler in the graph at all |
| **B** | a real `ProfileCollector`, present (every call site resolves it) but `set_enabled(False)` | never started | the **OFF** path's own cost — every call site checks the flag and does nothing |
| **C** | the same collector, `set_enabled(True)`, behind a real `ProfileWriter` on a temp file | writing | the **ON** path, records serialized, queued and written to a rotating JSONL file |

A-vs-B measures what the *injected but disabled* profiler costs. C-vs-B measures what *collecting*
costs. Measuring only C-vs-B would hide the cost of the off path, which §14.1 forbids.

The graph is wired by hand in the script (mirroring `bootstrap`'s `fake` profile and
`tests/runtime/helpers.build_runtime`) over in-memory stores, because `bootstrap.build()` has no
profiler-injection parameter. It is the same wiring in all three arms; only the `ProfilingWiring`
differs.

## 2. The workload

One **sample** is one *finite root*: the wall time from starting the work that opens a root trace to
the moment that work finishes. Timing always happens **outside** the profiler, so the same
measurement exists in all three arms. It never uses `Runtime.settle`, which sleeps between polls and
would swamp a sub-millisecond delta.

How a root is driven depends on where its root trace is genuinely opened:

- `noop`, `ingest`, `wake` go through the Runtime's lane queue (the same `Lane.submit` the API path
  uses) and are timed until that item's lane future settles — the lane worker is what opens
  `runtime.accept` and adopts the trace.
- `mission` is timed around `run_dispatch` inside the detached `missions.execution` root the
  Missions executor itself opens.
- `repair` is timed around one direct agent ask inside the `runtime.accept` + `model.ask` scopes
  `Asks` would open; the shape failure, the re-ask and its `engine.repair` span all happen inside
  the real adapter.

The five kinds §14.1 asks for, cycled in this order so every batch carries the whole mix:

| Kind | What runs | Model calls per root |
|---|---|---|
| `noop` | a timer the Core has no rule for (`Core._timer` → `_noop`): model-free | 0 |
| `ingest` | one event through the real ingest pipeline; the gate answers `noise`, so it commits nothing and queues no wake | 1 |
| `wake` | one Commander wake (`SurfaceChangedTrigger`) over a **pending** `surface/wake` record and the space's real version — the trigger `Runtime.wake_due` builds | 1 |
| `mission` | one multi-stage `run_dispatch`: harness → artifact check → stage | 1 harness run |
| `repair` | one `OpenAIAgent` ask whose first answer breaks its shape, so the adapter's one re-ask runs against a fake transport | 2 POSTs |

The fake model sleeps a fixed 20 ms and reports fixed, checkable usage: `input_tokens=100`,
`output_tokens=20`, `cache_read_tokens=60`, `cost_known=False`. No network, no provider.

**The workload is checked, not asserted.** Every root's model touches are counted and compared
against the table above, and the summary prints the check (`path_check`). A run whose `noop` root
called the model, or whose `repair` root made one POST instead of two, reports a failed check rather
than a number that looks plausible. This check is only made at concurrency 1: the counters are per
arm, so inside a concurrent wave a root's delta also absorbs its neighbours' calls.

## 3. Schedule

§14.1's fixed design, as defaults in the script:

| Parameter | Default | Meaning |
|---|---|---|
| warm-up | 100 roots per arm per concurrency | JIT, page cache and lane threads settled before measuring |
| measured roots | ≥ 1000 per arm per concurrency (`--roots 1000`) | §14.1's floor |
| rounds | 5 (`--rounds 5`) | each round is a fresh app, so a run is 5 independent measurements |
| interleaving | ABBA rotation, `A B C` / `A C B` / `C A B` / `C B A` / `B C A` | no arm keeps a position, and every round reverses the previous order's bias |
| concurrency | 1 and 8 (`--concurrency 1,8`) | sequential and contended |
| sustained | 60 s on arm C at concurrency 4 | §14.2's "≥ 60 s representative load" |

Every round builds a **fresh** arm (new stores, new collector, new writer, new temp directory), so
no round inherits another's state. Arms inside a round run in the rotated order above.

## 4. What is reported per arm

`summary.json` carries, per arm per concurrency:

- **latency** of the root, p50 / p95 / p99 / min / max / mean / stdev, plus `count` (the sample
  size) — percentiles are nearest-rank, not interpolated;
- **per-kind** p50/p95/p99 and counted model calls, so a change in the mix cannot hide inside a
  root aggregate;
- **per-round p50 and p95**, which is what makes the noise band computable;
- **CPU time per root** (`process_time_ns`); at concurrency > 1 it is the batch total amortised
  equally, because process CPU cannot be attributed to one root inside a wave;
- **queue peak** and queue end depth, **collector drops** and **writer drops**;
- **writer drain throughput** in records/s and bytes/s, records accepted vs written, and the
  writer's final state;
- **profile log facts** read back from arm C's own file: records, trace summaries, span ends, usage
  atoms, token totals, and `dropped_records` inside the summaries;
- **shutdown duration**, per round.

## 5. The gates, copied from §14.2

`B` is compared to `A`; `C` is compared to `B`. Each delta is `measured − reference` on the root
percentile of that arm, per concurrency:

| Comparison | Percentile | Allowed delta |
|---|---|---|
| B vs A | root p50 | `max(0.1 ms, 1%)` of A's p50 |
| B vs A | root p95 | `max(0.5 ms, 2%)` of A's p95 |
| C vs B | root p50 | `max(0.5 ms, 3%)` of B's p50 |
| C vs B | root p95 | `max(1 ms, 5%)` of B's p95 |

Plus, also from §14.2:

- **p99 is reported** for both comparisons; averages are never allowed to hide a tail.
- **OFF path**: no profile record is written, no writer thread starts, no new scheduled task appears.
- **Sustained** (≥ 60 s on C): no drops, no growth in active traces or queue depth, and the writer
  keeps up — measured as the written total still advancing over the second half of the run, not as
  "the queue looked short".
- **Shutdown** adds no more than 1 s of waiting because of the writer.

A gate is never widened after the fact. If a delta is inside the round-to-round noise, the report
says so and prints the band; it does not quietly pass.

## 6. Results

**Verdict: the performance gate did not pass on the machine it was measured on.** Seven of its eight
lines passed in the recorded run; the eighth missed by 0.008 ms, and every miss sits inside a
round-to-round noise band 7–50× larger than the allowance. **No claim of low overhead is made**
(§14.3 of the design doc forbids it before the gate passes), and **the gate was not widened**. The
data and the reason are below; §6.9 states what would settle it.

Three runs on the same machine, same build, same command (`--roots 1000 --rounds 5`, then
`--rounds 9` for the third):

| Run | Load average 1/5/15 m at start | Performance gate | Lines passing | Structural | Sustained |
|---|---|---|---|---|---|
| R1 (recorded) | 6.16 / 5.85 / 5.09 | fail | 7 / 8 | pass | pass |
| R2 | 8.58 / 6.45 / 5.44 | fail | 6 / 8 | pass | pass |
| R3 (`--rounds 9`) | 8.42 / 7.31 / 6.01 | fail | 5 / 8 | pass | pass |

The machine was not idle: the owner's desktop session (Chrome, the PPMA Electron shell, WindowServer)
and two other checkouts' test runs held a load average of 5–8.6 throughout, and it rose across the
three runs. A laptop cannot be made quiet by asking; §6.9 records what the measurement needs.

### 6.1 Environment (R1)

| Item | Value |
|---|---|
| Machine / chip | Apple M2 Pro (arm64) |
| CPU count | 10 |
| OS | macOS-14.4.1-arm64-arm-64bit |
| Python | CPython 3.12.13 |
| Output filesystem | `/dev/disk3s5`, apfs, `/System/Volumes/Data` |
| Build SHA | `bd72b1b63d3db21424cf056a91e918899a32db29` (the branch point) |
| Working tree | dirty: the benchmark measured the feature branch's working tree, 52 uncommitted files |
| Load average at start (1/5/15 m) | 6.16, 5.85, 5.09 |
| Run started (UTC) | 2026-10-27T03:54:16+00:00 |

The numbers below belong to that tree: the `Build SHA` above plus the 52 feature files. The branch
was afterwards rebased onto a newer `main` (to keep the PR mergeable) with the profiler code
unchanged, but the code it wraps did move, so these deltas measure the profiler against
`bd72b1b6`'s tree, not against the rebased head. Re-running §5's command on the rebased head would
re-measure, not interpret, them.

### 6.2 Root latency per arm (R1, pooled over 5 rounds)

Percentiles are nearest-rank over all measured roots — the value at rank `ceil(q·n)`, clamped to
`[1, n]`, so a six-root sample's p50 is its third smallest; `cpu/root` is process CPU amortised
over the roots of that arm.

| Concurrency | Arm | Roots | p50 (ms) | p95 (ms) | p99 (ms) | CPU per root |
|---|---|---|---|---|---|---|
| 1 | A | 1000 | 23.308 | 50.265 | 56.694 | 2.062 ms |
| 1 | B | 1000 | 23.090 | 50.257 | 56.571 | 2.031 ms |
| 1 | C | 1000 | 23.434 | 49.849 | 52.220 | 2.417 ms |
| 8 | A | 1000 | 25.993 | 56.579 | 61.535 | 1.454 ms |
| 8 | B | 1000 | 26.260 | 56.958 | 67.119 | 1.513 ms |
| 8 | C | 1000 | 26.809 | 56.521 | 62.055 | 1.739 ms |

The workload check passed in every arm: each root kind made exactly the model calls §2 predicts
(`noop` 0, `ingest` 1, `wake` 1, `mission` 1 harness run, `repair` 2 POSTs), so no delta below is a
different amount of work.

### 6.3 Gate verdicts (R1)

| Gate | Conc | Delta (ms) | Allowed (ms) | p99 delta (ms) | Verdict |
|---|---|---|---|---|---|
| B vs A p50 | 1 | -0.2176 | 0.2331 | -0.1228 | pass |
| B vs A p95 | 1 | -0.0083 | 1.0053 | -0.1228 | pass |
| C vs B p50 | 1 | +0.3438 | 0.6927 | -4.3515 | pass |
| C vs B p95 | 1 | -0.4085 | 2.5129 | -4.3515 | pass |
| B vs A p50 | 8 | **+0.2676** | 0.2599 | +5.5837 | **fail** |
| B vs A p95 | 8 | +0.3790 | 1.1316 | +5.5837 | pass |
| C vs B p50 | 8 | +0.5488 | 0.7878 | -5.0642 | pass |
| C vs B p95 | 8 | -0.4368 | 2.8479 | -5.0642 | pass |

The single failure is `B vs A root p50` at concurrency 8: a delta of +0.2676 ms against an allowance
of 0.2599 ms — **0.0077 ms outside**, on a reference of 26 ms. B is the profiler *switched off*; its
whole call-site cost is one attribute read and a branch (no allocation: `trace`/`span`/`capture`/
`enqueue` all return a shared immutable sentinel). A positive delta of that size is not a plausible
result of those instructions; §6.5 shows the per-round deltas of that same comparison swing
±1.4 ms. Read the line as "not distinguishable from zero at this measurement quality", not as
evidence that switching the profiler off costs a quarter of a millisecond.

### 6.4 The same gates on the other two runs

Same build, same command, later and busier. This is the stability of the measurement, not three
independent opinions to choose from:

| Gate | Conc | R1 delta | R1 | R2 delta | R2 | R3 delta | R3 |
|---|---|---|---|---|---|---|---|
| B vs A p50 | 1 | -0.218 | pass | +0.106 | pass | +0.027 | pass |
| B vs A p95 | 1 | -0.008 | pass | +0.292 | pass | +0.469 | pass |
| C vs B p50 | 1 | +0.344 | pass | +1.192 | **fail** | +0.270 | pass |
| C vs B p95 | 1 | -0.409 | pass | +0.667 | pass | -1.193 | pass |
| B vs A p50 | 8 | +0.268 | **fail** | -0.302 | pass | +1.379 | **fail** |
| B vs A p95 | 8 | +0.379 | pass | -1.873 | pass | +2.835 | **fail** |
| C vs B p50 | 8 | +0.549 | pass | +1.032 | **fail** | +0.931 | **fail** |
| C vs B p95 | 8 | -0.437 | pass | +0.688 | pass | +0.157 | pass |

Two things follow, and both are reported rather than explained away:

- **Concurrency 1 is inside the gate in all three runs except one line** (R2's `C vs B p50`,
  +1.19 ms against 0.74 ms). Every B-vs-A line at concurrency 1 passes in every run.
- **Concurrency 8 is a coin flip**: the same comparison passes in R2 (-0.302) and fails in R3
  (+1.379) with the same code, on deltas that change sign. That is a measurement that cannot
  resolve the gate, not a configuration that sometimes costs 1.4 ms.

### 6.5 Noise band

The pooled delta recomputed per round. A delta smaller than this band is not a cost anyone can
claim; §14.2 says to report it as noise rather than to widen the gate.

| Comparison | Conc | Per-round p50 deltas (ms) | Min | Max | Spread |
|---|---|---|---|---|---|
| B vs A | 1 | +0.222, +0.127, +0.251, -0.287, -0.189 | -0.287 | +0.251 | 0.538 |
| C vs B | 1 | -1.229, +1.973, -0.258, +0.793, +0.989 | -1.229 | +1.973 | 3.202 |
| B vs A | 8 | +0.778, -0.429, +0.512, +1.429, -0.158 | -0.429 | +1.429 | 1.857 |
| C vs B | 8 | +1.616, +0.609, +0.249, -0.303, +0.641 | -0.303 | +1.616 | 1.919 |

At concurrency 8 the round-to-round spread (1.86 ms for B-vs-A) is **7× the allowance** (0.26 ms).
In R3 the same spread reached 10.0 ms and 13.8 ms — 36–49× the allowance. The failed lines of §6.3
and §6.4 are all well inside their own band; the passing lines are too. The gate's allowance is
smaller than this machine's noise, so no run on it can settle the question.

### 6.6 OFF-path structural gates (R1, identical verdicts in R2 and R3)

| Gate | Evidence | Verdict |
|---|---|---|
| OFF writes no profile record | 0 records in arm A, 0 in arm B, per round | pass |
| OFF starts no writer thread | 0 writer threads in arm B, all 5 rounds | pass |
| OFF path schedules no asyncio timer or task (source) | static scan of the OFF-path modules | pass |
| OFF adds no task over the bare no-op | no extra task at either concurrency | pass |
| Shutdown adds no more than 1 s | +0.0020 s (conc 1), +0.0014 s (conc 8) against 1.0 s allowed | pass |

These are the gates that can be resolved on a noisy machine, because they are counts, not timings:
the OFF path emits nothing, starts no thread, schedules no timer and adds no task. They passed in
all three runs.

### 6.7 Sustained load (arm C, R1)

60 s at concurrency 4, cycled root kinds:

| Measure | Value |
|---|---|
| Requested / actual duration | 60 s / 60.03 s |
| Roots completed | 6744 (112.3 roots/s) |
| Collector drops / writer drops | 0 / 0 |
| Queue peak / capacity | 12 / 4096 |
| Queue depth at end | 0 |
| Active-trace peak | 1 |
| Records accepted / written | 56507 / 56507 |
| Writer drain | 941 records/s, 55.0 KiB/s |
| Final writer state | `stopped` |
| Trace summaries flagged `partial` | 587 |

The sustained verdict was `pass` in all three runs (R2: 6608 roots, 0 drops, 55368/55368 records,
923 records/s; R3: 6160 roots, 0 drops, 51616/51616 records, 860 records/s). Nothing was dropped and
the queue never grew: the writer keeps up at ~900 records/s, four times the peak offered rate, and
the queue was empty at the end of both halves of the run.

`partial: true` on some summaries is expected, not a fault: `_write_summary` flags a trace whose
usage is incomplete, and the model-free roots (`noop`, `ingest` when the gate answers `noise`) have
no usage atom to complete. `dropped_records` is 0 in every one of them, so nothing was lost — the
flag is doing its job of saying "this total is not the whole truth".

### 6.8 Per-kind p50, and the model-free root (R1)

The pooled p50 mixes a 0.3 ms model-free root with a 48 ms repair root, so it is a poor place to
look for the profiler's own cost. Split by kind, and additionally by CPU time (which scheduling
waits cannot inflate):

| Conc | Kind | A p50 (ms) | B p50 (ms) | C p50 (ms) | B−A (µs) | C−B (µs) |
|---|---|---|---|---|---|---|
| 1 | `noop` | 0.3056 | 0.3028 | 0.4370 | **-2.8** | **+134.2** |
| 1 | `ingest` | 22.6189 | 22.6661 | 23.0120 | +47.2 | +345.9 |
| 1 | `wake` | 25.7365 | 25.6552 | 26.0027 | -81.3 | +347.5 |
| 1 | `mission` | 22.0035 | 21.9776 | 22.2254 | -25.9 | +247.8 |
| 1 | `repair` | 47.5483 | 47.9825 | 47.8400 | +434.2 | -142.5 |
| 8 | `noop` | 7.4164 | 7.4467 | 7.9517 | +30.3 | +505.0 |
| 8 | `ingest` | 25.0392 | 25.1363 | 25.7268 | +97.1 | +590.5 |
| 8 | `wake` | 26.3312 | 27.1110 | 27.2937 | +779.8 | +182.7 |
| 8 | `mission` | 26.5912 | 27.0886 | 27.4706 | +497.4 | +382.0 |
| 8 | `repair` | 53.6280 | 54.1583 | 54.4085 | +530.3 | +250.2 |

What these numbers actually support, stated as narrowly as the data allows:

1. **The OFF path is free within measurement resolution on the root that has no model.** On the
   `noop` root — no fake model at all, just a lane submit, a Core timer with no rule, and the lane
   future — switching the real collector in and leaving it off moved p50 by **−2.8 µs** at
   concurrency 1 (R1) and −3.3 µs (R2). That root costs ~300 µs, so the OFF path is under 1 % of it,
   and its sign is negative in both runs.
2. **Collection costs a few hundred microseconds of CPU per root.** `cpu_ns_per_root` at
   concurrency 1: A 2.062 ms, B 2.031 ms, C 2.417 ms — **+386 µs** for C over B. On the model-free
   root, wall-clock C−B is +134 µs (R1) / +301 µs (R2) for a trace of a handful of spans, i.e. tens
   of microseconds per emitted record including serialisation, the queue hand-off and the writer
   thread.
3. **Everything else in the table is inside the noise.** The concurrency-8 rows move ±0.8 ms and
   change sign between runs; `repair`'s C−B is *negative* at both concurrencies. None of it should
   be quoted as overhead.

### 6.9 What would settle it

The gate is sound; this machine could not resolve it. A run that can settle it needs:

- **an idle machine** (load average under 1), no browser, no Electron shell, no concurrent test run —
  the round-to-round spread must come down to well under the allowance before a pass means anything;
- the same command and the same build SHA, so the numbers are comparable: `--roots 1000 --rounds 5`
  at minimum, and more rounds reduce the pooled error further (`--rounds 9` was tried here; it did
  not help because the machine, not the sample size, was the limit);
- the run's `summary.json` kept beside the numbers it produced (§7 explains why it is not committed),
  so §6.3 can be cited from a file rather than transcribed.

Until such a run exists, the honest statement about #1530's overhead is the one in §6.8: **the OFF
path is free within measurement resolution, and collection costs hundreds of microseconds of CPU
per traced root** — which is the useful, defensible claim, and is not the same as "the gate passed".

## 7. Raw data

`scripts/profile_benchmark.py --out DIR` writes two files into `DIR`:

- `samples.jsonl` — one line per measured root: `arm`, `concurrency`, `round`, `kind`,
  `latency_ns`, `cpu_ns`, `queue_depth`, `active_traces`.
- `summary.json` — environment, config, per-arm statistics, per-round values, gate verdicts with
  their arithmetic, the noise band, the structural gates, the sustained result, and the limitations
  below. Its `informational` list holds the measurements that are printed but deliberately never
  gated: today the pending-loop-timer delta, which is not attributable to one arm because the loop
  is shared. The closing stdout summary repeats the same two blocks.

Raw samples are **not** committed to git: they are machine-specific and reproducible from the
script. The numbers belong in §6, with the command and the build SHA that produced them. A run is
only comparable to another run when the SHA, the delay, the roots and the concurrency match.

The three runs reported in §6 are:

| Run | Command | `--out` | Environment (per `summary.json`) |
|---|---|---|---|
| R1 (recorded) | `profile_benchmark.py --out /tmp/ppma-profile-bench` | `/tmp/ppma-profile-bench` | SHA `bd72b1b6`, 52 dirty files, 1000 roots × 5 rounds, load 6.16/5.85/5.09 |
| R2 | the same | `/tmp/ppma-profile-bench-2` | same SHA and tree, 1000 × 5, load 8.58/6.45/5.44 |
| R3 | `… --rounds 9` | `/tmp/ppma-profile-bench-3` | same SHA and tree, 1000 × 9, load 8.42/7.31/6.01 |

Each directory holds `samples.jsonl` and `summary.json`; the tables in §6.2–§6.8 are read from
`summary.json` and the raw samples of R1, not transcribed by hand. The tree was uncommitted when
measured, so the SHA identifies the branch point, and every number here describes that working tree
at that moment.

## 8. What this does not measure

Stated plainly, because a benchmark that hides its edges invites the wrong conclusion:

1. **Real provider network behaviour.** The model is a fixed 20 ms fake. No HTTP, DNS, TLS, provider
   latency, streaming, rate limiting or 429/5xx path is in any arm. §14 explicitly excludes
   provider jitter from this gate.
2. **The API/HTTP layer.** This repository has no `api`-component span, so no ASGI request is
   measured. The measured surface is Runtime, lanes, Core, Ingestor, Commander, agents and Missions.
3. **A rule-driven wake.** This graph wires no plug-ins, so no rule ever issues a command and no
   commit would leave a wake record. The one pending `surface/wake` record a `wake` root consumes is
   written directly, with the same state-store `commit` call and the same record shape
   `core/commander/wakes.py` reads. It is preparation, never measured, and identical in all arms.
4. **Slow / full disk, queue overflow, rotation pruning.** §14.2 asks for these; a healthy temp
   filesystem is all this harness measures, so rotation, backup pruning and the degraded-write path
   are unverified here.
5. **Long-run memory growth.** Queue depth and active traces are sampled; RSS is not.
6. **A laptop's thermal and scheduling drift.** On a busy machine the round-to-round noise can be
   tens of times the gate's allowance — that is exactly what happened here (§6.5) — so a delta is
   never reported as a cost unless it clears the band, and never as a pass unless the gate says so.

## 9. Reproducing the recorded run

```sh
uv run --locked python scripts/profile_benchmark.py --out /tmp/ppma-profile-bench
```

Full defaults take roughly 8–12 minutes on an Apple M2 Pro: 1000 roots × 5 rounds × 3 arms at
concurrency 1, the same at concurrency 8, plus 100-root warm-ups per arm per concurrency and the
60 s sustained run. A quick shape check that is **not** gate data:

```sh
uv run --locked python scripts/profile_benchmark.py --out /tmp/ppma-bench-smoke \
  --roots 12 --rounds 2 --warmup 2 --concurrency 1,8 --sustained-seconds 0
```

`--fail-on-gate` makes the script exit non-zero when a gate fails, which is what a CI step would
use. The script writes only inside `--out` and a temp directory it deletes; it never touches the real
data directory and makes no network call.
