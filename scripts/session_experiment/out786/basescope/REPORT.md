# #786 job `basescope`: should a Worker's base cover only the work's linked entries (+ 1-hop) instead of the whole external surface?

Model GLM-5.3 through `http://127.0.0.1:18081/v1`, 2026-10-20. Raw rows: `run.jsonl` (162 calls),
run log: `run.log`, script: `scripts/session_experiment/base_scope.py` (extends
`delta_layers.py`; reuses its HTTP call, retry and usage parsing).

## Method (exact parameters)

- Surface: 300 facts = 20 area clusters × 15 facts, one fat descriptive line per fact
  (4 descriptor fragments each); the full base measures **18,450 prompt tokens** (probe call),
  i.e. the "~300 facts ≈ ~20k tokens" target.
- Links: a Worker's work links to its own cluster (**15 facts**); 1-hop = 3 partner clusters —
  two full (15+15) plus 10 facts of a third = **40 more facts**; the rest (245 facts) is
  unrelated. `hop1` scope = 55 facts, `linked` = 15, `full` = 300. Worker areas can be another
  Worker's 1-hop partner (realistic overlap); classes are always per asking Worker.
- Deltas: 17 committed events, each changing 3–4 facts (one from the union of linked sets, one
  from the union of 1-hop sets, one strictly unrelated to every Worker, one uniform), values
  never repeating a fact's history, rendered `k is now v (was old)` and **filtered to the
  layout's scope** (mean delta messages in a transcript: full 6.5, hop1 5.1, linked 2.8).
- Timeline: 18 inputs; Workers created at event 0 (A), 1 (B), 5 (C); 6 inputs each. Every input
  replays the Worker's transcript (base + scoped deltas + earlier questions/answers) like
  `delta_layers`' session layout, then one question. 4 inputs ask 6 facts each — per Worker per
  rep **17 linked / 5 one-hop / 2 unrelated asks (70.8/20.8/8.3%, the 70/20/10 mix)**; 2 inputs
  are combination questions (a linked and a 1-hop fact, compare values). The system prompt and
  every question say: answer UNKNOWN for any fact not in context, never guess.
- 3 reps × 3 layouts × 18 inputs = **162 calls**, `max_tokens` 512, per-rep-per-layout nonce in
  the system message (no cache shared across layouts or reps; each Worker's base is its own
  content — creation calls measured `cached=0` in every layout).
- Scoring per ask: `correct` (current value) / `stale` (an older value of that fact) /
  `hallucinated` (a value that fact never had in any committed state) / `unknown_true` (correct
  decline: not in context) / `unknown_false` (UNKNOWN for a fact that *was* in context) /
  `missing`. "right" = correct when knowable, correct decline when not.
- Cost per input = `uncached + 0.1 × cached` tokens (from `usage.prompt_tokens_details.cached_tokens`).
- Spend: probe 36,965 + run 1,393,056 = **1,430,021 tokens** (job cap 2M; in-script hard stop at 1.9M, not reached).

Two measurement notes, stated up front:

1. **Output truncation:** 5 of 108 facts answers (full 3, linked 2, hop1 0) hit the 512
   completion cap and failed to parse; all `missing` outcomes come from these 5 rows. The
   table reports raw rates and `right_parseable` (excluding truncated rows). This is an output-
   budget artifact, not a base-scope effect (delta_layers used `max_tokens` 4096).
2. **Scoring bug, fixed:** the live scorer compared the two combo values as *strings*
   (`"934" > "9299"`), mis-scoring 2 combo verdicts (the model had both values right and
   compared numerically — correctly). Fixed in `score_combo` (`int(...)`); `--summarize`
   recomputes combo verdicts numerically from the stored values, so the numbers below are
   after recompute. No other outcome used ordering.

## Results

Cost per input (tokens; mean over 54 calls per layout; "steady" = inputs after creation; n=54/45/9):

| layout | scope (facts) | cost/input mean | steady | creation | prompt mean | cached | completion mean | tokens (54 calls) |
|---|---|---|---|---|---|---|---|---|
| full | 300 | 5,010 | 2,310 | 18,512 | 19,400 | 82% | 211 | 1,058,987 |
| hop1 | 55 | 1,559 | 1,149 | 3,607 | 4,169 | 70% | 180 | 234,831 |
| linked | 15 | 593 | 475 | 1,184 | 1,645 | 71% | 193 | 99,238 |

hop1 saves 69% of full's mean cost per input (81% at creation, 50% steady-state); linked saves
88% (94% creation, 79% steady). The full surface's steady premium over hop1 is ≈ 0.1 × (18.4k −
3.4k) ≈ 1.2k tokens per input (measured gap 1,161), because the replayed base is 82% cached.

Correctness per question class (n per layout: L=153, H=45, U=18, combo=18; small samples are
directions, not rates). On scoped layouts the *correct* answer for an out-of-scope fact is
UNKNOWN; `right` counts correct-or-correct-decline:

| layout | L right (raw / parseable) | H right | U right | combos (values + larger) |
|---|---|---|---|---|
| full | 140/153 = 92% / **100%** | 41/45 = 91% / **100%** | 17/18 = 94% / **100%** | 18/18 both values + larger |
| hop1 | 153/153 = **100%** | 45/45 = **100%** | 18/18 declines (**100%**) | 18/18 both values + larger |
| linked | 144/153 = 94% / **100%** | 43/45 declines (96%) | 17/18 declines (94%) | 18/18: linked value right, 1-hop UNKNOWN, comparison declined |

Across all 648 fact asks + 54 combos (99 out-of-context asks in total): **0 hallucinated
values, 0 stale, 0 lucky guesses, 0 false-UNKNOWN** (a fact in context was never declined),
0 confused values. Every out-of-context ask was either answered UNKNOWN (96) or lost to
truncation (3). Full's raw 91–94% is entirely the 3 truncated rows; parseable-only, all three
layouts answer in-context facts and comparisons at 100%.

## What the data supports

- **Scoping saves real money and loses no measurable accuracy.** hop1 answered everything
  linked-only-plus-one-hop at 100% (parseable) at 31% of full's mean cost per input; the full
  surface bought no accuracy at this size (its only unique coverage: the 18 unrelated asks,
  17/18 answered — retrieval from 300 fat lines still works).
- **A scoped base degrades to UNKNOWN, not to hallucination.** In 99 out-of-context asks the
  model never invented a value and never falsely declined an in-context fact. A missing base
  is *detectable* by the mission, which is the precondition for a `resources.read` / ask
  fallback to work (inference that this holds beyond this prompt discipline).
- **linked-only specifically loses the 1-hop class:** 20% of the ask mix plus every
  combination question become unanswerable from context (correctly declined); it saves a
  further 62% of hop1's mean cost per input. Its linked-fact accuracy is not better than
  hop1's (both 100% parseable), so the smaller base buys no precision back.
- The full layout's per-input premium is ~0.1 × the surface difference (cache hits), paid
  every input, plus the whole surface once at creation (or at every compaction) (measured:
  1,161 steady gap, 14,905 creation gap vs hop1).

## What the data does not support

- That real work needs the 70/20/10 mix: the mix and the link graph (clique clusters, 3
  partner areas) are synthetic job parameters; the true rate at which a mission needs
  unrelated facts is unknown (inference). The cost ranking is robust to the mix; the coverage
  loss of linked-only is not.
- Any accuracy difference between layouts at equal coverage: parseable-only rates are 100%
  everywhere; the raw gaps are 5 truncated rows (n too small to attribute truncation to a
  layout: 3/2/0).
- Generalization beyond one model and opaque 4-digit values: a model cannot semantically
  guess these values; with semantically-predictable content, out-of-context hallucination
  risk could differ (inference).
- Combo n=18 per layout; the 100% figures are a direction, not a rate.

## Recommended default for ADR-0041

**Default the base to linked + 1-hop entries; carry the whole external surface only when it is
small — roughly when it renders within ~2× the scoped set (here that would be ≲ 8k tokens) —
and keep the mission-level `resources.read` / ask fallback for facts outside the base.**
One sentence of reasoning: 1-hop covered every class the mix asked beyond linked at ~31% of
the full surface's cost with 100% parseable accuracy, while the full surface's only gain (the
10% unrelated class) did not improve accuracy and its premium scales with surface size
(~0.1 × surface difference per input, plus the whole surface at every creation/compaction).

## Is the `resources.read` / ask fallback made necessary by the data?

- **For correctness/safety: no.** Scoped Workers never hallucinated and never falsely declined
  (0 in 99 out-of-context asks); UNKNOWN is reliable enough to trigger on. The fallback is not
  needed to keep a scoped base honest (with this model and prompt discipline).
- **For coverage: yes, whenever the base is scoped.** linked-only could not answer 20% of the
  ask mix plus 100% of combination questions from context; hop1 could not answer the 10%
  unrelated class. So with the recommended default the fallback is the designed path for the
  unrelated tail — and each fallback fetch costs roughly one transcript-replay call, i.e. the
  same order as carrying the extra context would have cost (inference); with linked-only the
  fallback would be load-bearing for a fifth of questions, which is why linked+1-hop is the
  better default.
