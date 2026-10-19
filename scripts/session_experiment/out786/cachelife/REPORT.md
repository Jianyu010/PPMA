# Cache lifetime after last use — GLM-5.3 on the csi gateway (#786, job `cachelife`)

**Question.** How long does the csi gateway keep a GLM-5.3 cached prefix after its last use,
beyond the ≥ 10 min already measured (2026-10-19: hits at 120/300/600 s idle, #784 notes)? And
does a prefix survive while other traffic runs (eviction under load)?

## Method

- Gateway `http://127.0.0.1:18081/v1`, model `GLM-5.3`, direct `/chat/completions` through
  `delta_layers.call` (4 attempts, 10/20/30 s backoff). Cached tokens read from
  `usage.prompt_tokens_details.cached_tokens`; a usage-dump row in `results.jsonl` (`usage_probe`)
  confirms the gateway fills that field.
- One run, nonce `294035673`, 2026-10-19 16:21:55–19:23:10 UTC. 18 prefixes, each a unique
  nonce message + 2 filler-fact messages (278 fact lines, filler sized by a calibration call to
  ~8k tokens): 16 gap prefixes (2 per gap; gaps 15, 20, 30, 45, 60, 90, 120, 180 min),
  1 control, 1 refresh chain.
- Warm-up: each prefix called once (`max_tokens` 16). Bases measured 8,042–8,073 prompt tokens
  (mean 8,057). The control was immediately re-sent with a short new final question (idle ≈ 2 s):
  full hit 8,000/8,051 — the probe shape sees hits.
- Each gap prefix probed **exactly once**, at warm-up + gap: the same 3 messages plus one short
  new question (~30 tokens; prompts 8,072–8,100, `max_tokens` 32). A probe refreshes the prefix
  it hits, so a second probe would measure the probe's own gap.
- Refresh chain: one prefix re-used every 9 min for 3 h (20 calls, each a different short
  question). The run's own traffic — 17 other warm-ups, the 16 probes, the chain itself — is
  the concurrent load.
- Incident (does not affect the measurements): my tooling killed the launcher 3 min after the
  warm-ups finished (process-group kill; `nohup` does not protect against it). `--adopt`
  rebuilt the prefixes — they are deterministic in the run nonce — and resumed the exact
  schedule before the first event was due (first event 16:31:41, adoption 16:26:45; the
  `adopted` row marks it). Probe idle times landed exactly on 900.0/1200.0/…/10800.0 s; no
  event was missed or doubled. The run process then ran detached via `setsid` to completion.
- Spend: 57 model calls, 449,149 prompt+completion tokens in the main run (cap 600k, enforced
  in the script before every call); 26,028 more for the mechanics smoke run
  (`smoke_results.jsonl`) and a short-interval stability check (`stability_check.txt`).
  Job total 475,177 ≤ 600k.

## Results

Hit ratio per idle gap (n = 2 prefixes per gap; class: full ≥ 0.9×base, miss ≤ 0.1×base,
partial between; every observation was either ~0.994 or exactly 0 — no partial hits):

| gap (min) | prefix | idle (s) | base | prompt | cached | class | other calls in between | other prompt tokens |
|---:|---|---:|---:|---:|---:|---|---:|---:|
| 15 | g15m-b | 900.0 | 8073 | 8105 | 0 | miss | 12 | 96,713 |
| 15 | g15m-a | 900.0 | 8057 | 8088 | 0 | miss | 2 | 16,185 |
| 20 | g20m-b | 1200.0 | 8049 | 8081 | 0 | miss | 19 | 153,212 |
| 20 | g20m-a | 1200.0 | 8061 | 8093 | 0 | miss | 15 | 121,006 |
| 30 | g30m-b | 1800.0 | 8042 | 8072 | 0 | miss | 19 | 153,313 |
| 30 | g30m-a | 1800.0 | 8055 | 8085 | 0 | miss | 12 | 96,884 |
| 45 | g45m-a | 2700.0 | 8057 | 8089 | 0 | miss | 19 | 153,382 |
| 45 | g45m-b | 2700.0 | 8043 | 8074 | 0 | miss | 14 | 113,121 |
| 60 | g60m-a | 3600.0 | 8065 | 8096 | 0 | miss | 20 | 161,497 |
| 60 | g60m-b | 3600.0 | 8055 | 8086 | 0 | miss | 18 | 145,414 |
| 90 | g90m-a | 5400.0 | 8063 | 8094 | 0 | miss | 27 | 218,066 |
| 90 | g90m-b | 5400.0 | 8050 | 8082 | 0 | miss | 22 | 177,823 |
| 120 | g120m-b | 7200.0 | 8069 | 8100 | 0 | miss | 41 | 330,997 |
| 120 | g120m-a | 7200.0 | 8069 | 8099 | 0 | miss | 31 | 250,449 |
| 180 | g180m-b | 10800.0 | 8062 | 8094 | 0 | miss | 47 | 379,594 |
| 180 | g180m-a | 10800.0 | 8058 | 8089 | 0 | miss | 44 | 355,454 |

- **0/16 full hits at every idle gap from 15 to 180 min** (n=2 per gap). Largest gap with a
  full hit: none in this run; from the 2026-10-19 measurement, 10 min. Smallest gap with a
  miss: 15 min. No partial hits anywhere.
- **Refresh chain: 20/20 full hits.** The same 8,049-token base, re-used every 537.1–540.0 s
  for exactly 3 h (16:31:42–19:22:41), returned cached = 8,000 on every call (ratio 0.9939).
  By the 20th use, 28 other calls / 226,054 other prompt tokens (17 other 8k bases plus the 16
  probe prompts, ≈270k tokens of distinct competing content) had passed through the gateway
  since its warm-up.
- Control (idle ≈ 2 s): 8,000/8,051 (0.9937). A full hit serves ~99.4% of the base; the tail
  of the last message (~50 tokens) is re-processed, consistent with block-granular caching.
- Supporting checks (same gateway, same day): 14/14 full hits when re-using two ~900-token
  prefixes every ~2–4 s with a changed final question (`stability_check.txt`); one anomalous
  full miss at 27 s idle — 9 s after a hit on the same base — in the mechanics smoke run
  (`smoke_results.jsonl`, chain k=3; 1 anomalous miss in ~38 short-interval reuse calls,
  n=1, unexplained).

## What the data supports

1. An idle prefix is fully gone by 15 min: all 16 probes at 15–180 min idle returned
   cached = 0. Combined with the prior day's hits at 2/5/10 min idle, the idle lifetime on
   this gateway is **more than 10 min and at most 15 min** (the 10-min lower bound is the
   2026-10-19 measurement; the 15-min upper bound is this run, n=2 per gap).
2. Use keeps a prefix alive: re-use every ≤ 9 min gave 20/20 full hits over 3 h (n=1 prefix).
   No decay, no intermittent loss on the chain.
3. No eviction under load at this scale: the chain's entry stayed hit-eligible through ~270k
   tokens of distinct concurrent content and 28 other calls; and one 15-min cell missed with
   only 2 intervening calls (16k tokens), so the 15-min loss cannot be explained by traffic
   volume — it points to time-based expiry (inference).

## What the data does not support

- The exact TTL between 600 s and 900 s: no probe sat inside that window (the boundary also
  combines two days and two load patterns).
- Ruling out capacity eviction on busier gateways: only ~270k tokens of distinct cached
  content were in flight here; a capacity limit above that is not excluded, only one at or
  below it (inference).
- Other models, other gateways, or prefix sizes far from ~8k tokens: block granularity and
  admission thresholds may differ by size (a ~900-token prefix also hit fully, n=2 prefixes,
  but no other sizes were tested).
- Correctness: with `max_tokens` 32 GLM-5.3 spends the budget on reasoning, so answer texts
  are empty; the answers' accuracy was not measured (irrelevant to the cache question).
- Keep-alive economics beyond this arithmetic: a 9-min keep-alive costs ≈ 840 cost-units
  (0.1 × 8,000 cached + ~80 uncached + 32 completion), so 3 h of keep-alives ≈ 2.1 × base —
  more than the single 1.0 × base cold re-send they would avoid (inference; cost metric
  `uncached + 0.1 × cached` per the shared brief).

## Recommended default for the ADR (ADR-0041, Workers)

> A cached GLM-5.3 prefix on the csi gateway lasts **at least 10 and at most 15 minutes**
> after its last use; a prefix re-used at least every 9 minutes stays cached (3 h measured).
> Budget a full re-send for any Worker input that arrives more than ~10 min after that
> Worker's previous call, and do not spend keep-alive traffic to extend idle cache life.

Reasoning: every idle gap ≥ 15 min missed (n=2 per gap, one of them with only 2 intervening
calls) while the 9-min chain hit 20/20 for 3 h under the same load, and keep-alives cost
about twice the cold miss they would avoid. A Worker resumed within ~10 min of its last
input still gets its base for 0.1×; beyond that, expect the miss.

## Files

- `results.jsonl` — 61 rows: every call (prompt/cached/completion/wall_s/UTC timestamp) plus
  `start`/`sized`/`adopted`/`run_done` markers; `summary.json` — per-gap classification;
  `run.log` — stdout mirror (includes the post-run `summarize` traceback of the first
  process; fixed in the committed script, no measurement affected); `run_state.json` —
  monitor state; `smoke_results.jsonl`, `stability_check.txt` — supporting checks.
- Script: `scripts/session_experiment/cache_lifetime.py`
  (`python3 -m scripts.session_experiment.cache_lifetime --out DIR`; `--adopt` resumes a run
  whose process died after the warm-ups).
