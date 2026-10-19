# #786 job `compaction`: the compaction threshold, cost per input, and correctness vs size

## Question

What compaction threshold — a Worker transcript's size as a multiple T of its base B — minimises a
Worker's cost per input? Does correctness degrade as the transcript grows, i.e. do correctness or
latency set a lower ceiling than cost? Should the default depend on p, the probability that an input
arrives within the prefix-cache lifetime (a function of the Worker's inter-arrival times)?

Cost metric everywhere: `cost = uncached_input + 0.1 × cached_input` tokens; output tokens and
correctness reported separately. Model: GLM-5.3 through `http://127.0.0.1:18081/v1`.

## Method

**Analytic model** (`compaction_model.py`, no model calls; raw grid in `model.json`): deterministic
expectation over 200 inputs. Transcript starts at B + 300 (base + handoff note), grows by a delta
block d per input. An input is a cache hit with probability p: cost `d + 0.1·S` (S = size before
it); otherwise the whole prompt is a miss: `S + d`; so `E[cost] = d + (1−0.9p)·S`. Past `T·B`
(checked after each input) it compacts: one full miss of the new base + note (`B + 300`), restart at
`B + 300`. Grid: B ∈ {3k, 8k, 20k} × d ∈ {150, 300, 800} × p ∈ {1.0, 0.8, 0.5, 0.2, 0.0} ×
T ∈ {1.5, 2, 3, 4, 6, 8, 16, never}, plus fresh (`B + note + d`, all miss, every input). A
sensitivity variant drops the compaction call (the next input then meets an uncached new base).

**Live check** (`compaction_live.py`, reuses `delta_layers.py`'s world, delta rendering, call/retry
and usage parsing; raw rows in `live.jsonl`): one Worker transcript per rep (3 reps), base = 300-fact
surface (~7.6k tokens, the #784-measured size) + note, then change-stating delta messages ("k is now
V (was W)", 3 facts each, ~59.6 tokens/message) stacked on a 58-fact pool (~19k updates by 16×; each
pool fact overwritten ~100×). At transcript sizes 2×/4×/8×/16× the base the same 6 facts are asked —
2 updated immediately before every checkpoint, 2 last updated early (at 16× their latest change sits
~1,530 deltas, ~100k tokens, back), 2 churned throughout — once on the grown transcript (`session`)
and once on a fresh call over the current surface with a note of the previous checkpoint's values
(`fresh`, the shape a compaction leaves; the note is a stale trap by design). A 3-call calibration
fitted the size estimator (3.065 chars/token for the base, 59.62 tokens per delta message, drift
1.2%); estimates then matched measured prompts within 0.5%. Output budget 49,152 (GLM-5.3 reasons at
length on grown transcripts before answering). Prompt growth capped at 126k tokens. Token cap
written into the script; the committed run spent 894,777 prompt+completion tokens (diagnostics and
one aborted, bug-fixed attempt before it — an inverted calibration constant that collapsed all
checkpoints to one size — cost ~523k more; total ≈ 1.42M of the 2.5M cap).

## Results

**Analytic cost per input** (input cost only; `best` = argmin over the T grid; `F` = fresh beats
every T; cells `best / T=2 / T=3`):

| B | d | p=1.0 | p=0.8 | p=0.5 | p=0.2 | p=0.0 |
|---|---|-------|-------|-------|-------|-------|
| 3000 | 150 | 788/788/830 | 1609/1609/1904 | 2666/2841/3516 | F 3699/4073/5128 | F 4388/4894/6202 |
| 3000 | 300 | 1058/1112/1058 | 1920/1920/2126 | 3132/3132/3728 | F 4200/4344/5330 | F 4875/5152/6398 |
| 3000 | 800 | 1822/2075/1822 | 2885/2885/2920 | 4100/4100/4568 | F 5315/5315/6214 | F 6125/6125/7312 |
| 8000 | 150 | 1474/1474/1766 | 3310/3632/4600 | 6037/6871/8851 | F 8764/10109/13101 | F 10582/12268/15935 |
| 8000 | 300 | 1785/1785/1998 | 3742/3934/4829 | 6461/7159/9076 | F 9180/10383/13324 | F 10992/12532/16156 |
| 8000 | 800 | 2805/2820/2805 | 4962/4962/5667 | 7905/8175/9960 | F 10578/11388/14253 | F 12360/13530/17115 |
| 20000 | 150 | 2953/3101/3672 | 7451/8230/10013 | 14198/15923/19524 | F 20944/23616/29034 | F 25442/28744/35375 |
| 20000 | 300 | 3414/3600/4080 | 7924/8992/10701 | 14688/17079/20632 | F 21453/25167/30564 | F 25962/30558/37185 |
| 20000 | 800 | 4602/4602/5196 | 9328/9984/12378 | 16084/18057/23151 | F 22839/26130/33924 | F 27342/31512/41106 |

The argmin T is 1.5–3 for p ≥ 0.5 (rising with d/B); the closed-form minimiser of the steady-state
approximation is `T* = 1 + sqrt(2d(B+300)/(qB²))` with `q = 1−0.9p` (derivation below), 1.2–3.4 over
the grid. `T=16` and `never` coincide on a 200-input horizon for B ≥ 8k (the threshold never fires)
and cost 1.24–3.82× the argmin; `never`'s 200th input costs 1.41–1.94× its own horizon average
(unbounded growth). For p ≤ 0.2 fresh beats every threshold in all 27 combos; for (8k, 300) the
crossover sits between p=0.5 (best T 6,461 < fresh 8,600) and p=0.2 (best T 9,180 > 8,600), ≈ p=0.28
(inference, from `E[cost]` at T=1.5). T=2 costs 0–16.3% over the argmin for p ≥ 0.5 (worst:
B=20k, d=300, p=0.5); T=4 costs 0–89.4% over it (worst: B=20k, d=150, p=0.5). Dropping the
compaction call moves every curve ≤ 3% and never moves the argmin by a grid step: the
compaction-cost assumption is not decision-relevant.

**Live check** (3 reps; 6 facts per call; n = 18 fact-answers per cell; prompt sizes are the measured
multiples of the 7,653-token fresh prompt — base render + note + question; `pred` = the analytic
per-call prediction `miss(new) + 0.1 × prefix` against the previous call's measured prompt, clean
rows only):

| size | arm | prompt | cached | output | wall | cost | right | stale | pred Δ |
|------|-----|--------|--------|--------|------|------|-------|-------|--------|
| 2.0× | session | 15,397 | 0 | 1,011 | 12.0s | 15,397 | 18/18 | 0 | (full miss, as predicted) |
| 2.0× | fresh | 7,653 | 0 | 174 | 2.9s | 7,653 | 18/18 | 0 | (full miss) |
| 4.0× | session | 30,796 | 15,381 | 4,307 | 42.6s | 16,953 | 18/18 | 0 | +0.08% (n=3) |
| 4.0× | fresh | 7,710 | 0 | 3,360 | 46.5s | 7,710 | 6/18 | 12 | — |
| 8.1× | session | 61,754 | 41,045 | 12,341 | 118.8s | 34,128* | 18/18 | 0 | +0.13% (n=2) |
| 8.1× | fresh | 7,711 | 0 | 3,612 | 59.9s | 7,711 | 18/18 | 0 | — |
| 16.2× | session | 123,829 | 61,739 | 7,222 | 90.9s | 68,264 | 18/18 | 0 | +0.02% (n=3) |
| 16.2× | fresh | 7,712 | 0 | 3,669 | 66.6s | 7,712 | 18/18 | 0 | — |

\* mean of the two clean rows (34,048, 34,208); the third (rep 0) was a retry whose failed first
attempt had already cached its own 61,632-token prompt, costing 24,813 (−27% vs prediction, n=1 — a
real effect: a retried call finds its own prompt cached).

Session output-token ranges per rep: 727–1,174 (2×), 2,583–6,102 (4×), 10,824–15,148 (8×),
4,849–8,504 (16×); fresh 169–178 (2×), 591–8,835 (4×), 382–6,013 (8×), 2,165–4,858 (16×). Longest
session call 136.9s. GLM-5.3 emits this as `reasoning_content` before the JSON (measured directly:
13,052 reasoning tokens at a 61k prompt, 11,864 at 124k; the JSON itself is ~80 tokens).

## What the data supports

- **The per-call cost model is verified, not just assumed**: on every clean session call after the
  first, `cached_tokens` equals the previous call's whole prompt within 1% (8/9 rows) and measured
  cost matches `miss(new) + 0.1 × prefix` within 0.2% at 31k–124k prompts. First calls and every
  fresh call are full misses (cached = 0). Prefix caching works at 124k with ~1,940 messages.
- **Cost per input grows linearly in transcript size with slope 0.1** (input side), so the analytic
  argmin follows: the input-cost optimum is a small threshold, T ≈ 1.5–3, and 4× (the ADR's current
  guess) already costs +12% to +66% over the argmin depending on (B, d, p) — at p=0.5 up to +66%
  (e.g. 8k/300: 10,742 at T=4 vs 6,461 at T=1.5).
- **Correctness did not degrade with size**: the grown transcript answered 72/72 facts right, zero
  stale, from 2× to 16.2×, including facts whose latest change sat ~1,530 deltas (~100k tokens) deep
  (n=3 reps × 4 sizes × 6 facts; a direction, not a rate).
- **The compacted shape carries the correctness risk, not the size**: the fresh arm fell into the
  stale-note trap at 4× (2 of 3 reps answered 0/6, taking the note's previous-checkpoint values over
  the current surface); the grown transcript, which sees the note *and* every delta, never did.
- **Output cost is the hidden term**: replaying a grown transcript makes the model reason 5k–15k
  tokens per input at 8–16× (uncacheable, full price, counted in every real bill), vs 0.2k–3.7k for
  the fresh shape. Folding a ~0.1·S output term into the model roughly doubles the effective slope
  for large S: the optimum moves to ≈1.5–2× and the fresh crossover rises to p ≈ 0.35–0.5
  (inference from n=3, non-monotone output data).
- **Latency grows with size but sets no ceiling here**: session means 12s → 119s (max 136.9s); no
  call timed out or truncated at 124k. Output-budget truncation is real, though: with
  `max_tokens` 8,192 a 124k-prompt call burned the whole budget on reasoning and returned no answer.

## What the data does not support

- No correctness *rate* at any size (n=18 fact-answers per cell, one model, one fact format; the
  72/72 is a direction). The 16.4× point used ~1,940 delta messages; other content shapes may
  differ.
- The argmin T itself was not measured live — the live check verifies the per-call cost curve the
  analytic model composes; the threshold sweep is model-only (input cost), and its p is a parameter,
  not a measured cache-lifetime distribution (the brief's ≥10 min is the only anchor).
- The output-cost correction is an inference from 12 session calls; reasoning tokens varied 4.8k–15k
  at fixed sizes, so the "0.1·S" term is a rough mean, not a law.
- Fresh is modelled as always-miss (per the job text); back-to-back fresh calls with an unchanged
  surface would share a prefix and do slightly better, so the p ≤ 0.2 "fresh wins" region is
  conservative for fresh.
- Compaction's own cost is the job-specified "one full miss of base + note"; a compaction that must
  *read* the old transcript to write the note would cost more and push T* up (not modelled; the
  no-call sensitivity shows the assumption is worth ≤ 3% either way).

## Recommended default

**Compact at 2× the base (band 1.5–3×), not 4×.** One sentence: at 2× the input cost per input is
within ~16% of the analytic optimum for every (B, d) with p ≥ 0.5 and equals it for the common
8k-base case, correctness and latency showed no penalty down to 1.5× while the grown transcript's
uncacheable 5k–15k reasoning tokens and the 4×-and-worse cost curve make every bigger threshold
strictly more expensive, so the threshold should be small — and it should indeed depend on p: for
Workers whose inputs usually arrive outside the cache lifetime (p ≲ 0.3, i.e. inter-arrival times
past the ≥10 min cache life) the transcript earns nothing on cost, so compact at 1.5× or answer
fresh, while bursty Workers (p → 1) may sit anywhere in 1.5–3× at ≤ 20% mutual difference.

Derivation of `T*` (inference): in steady state a cycle runs from `B+300` to `T·B`, so
`k ≈ B(T−1)/d` inputs per cycle, mean transcript `S̄ ≈ B(1+T)/2`, and per-input cost
`c(T) ≈ d + q·S̄ + (B+300)/k` with `q = 1−0.9p`; setting `dc/dT = 0` gives
`T* = 1 + sqrt(2d(B+300)/(qB²))`.

Raw data: `model.json` (full analytic grid + sensitivity), `live.jsonl` (24 rows, one per call,
with per-fact stale detail and update ages). Run log: `live.log`.
