# Does a tool-stripped transcript keep its edge for tool-using missions? (#786 `toolmission`)

## Question

#871 found, for single-shot calls without tools, that replaying a Worker transcript is far
cheaper than a fresh call and no less correct. Does that carry over to **tool-using missions**
when raw tool output is stripped from the stored transcript — and where does the saving come
from: the first step only, or every step?

## Method

A minimal OpenAI-tools agent loop (`scripts/session_experiment/tool_loop.py`) over the gateway
`http://127.0.0.1:18081/v1`, model `GLM-5.3`. Tools: `read_file` (16k-char cap), `write_file`,
`list_dir`, `run` (shell in the workspace, 30 s timeout, output capped at 4,000 chars). Every
step resends the whole conversation, as opencode does. `max_tokens` 8192 per call, at most 50
steps per mission. Framing (system message) and tool definitions are byte-identical in every
arm and run; each mission starts with its own nonce message, so runs share no cache except the
~1.6k-token framing+tools prefix and — in the `raw` arm, where sharing is the point — the seed's
conversation.

Lanes: all five #784 fixtures (`code`, `trip`, `course`, `health`, `mail`; the job required
`code` and `mail` at least). Per lane: one seed mission (its prompt asks it to end with
`DONE` plus a report of at most 200 words), snapshot the workspace, then follow-ups at grades
`same_task` and `same_project`, 2 reps each, three arms per follow-up, each from the same
restored post-seed snapshot, in the fixed order `raw`, `fresh`, `transcript` (`raw` first so it
resumes the seed's warm prefix cache — the favorable case for `raw`). Arms:

- `fresh`: framing + follow-up prompt.
- `transcript`: framing + a base message (the lane's file list and the seed's goal) + the seed's
  report (assistant message, no truncation was needed: seed reports were 20–173 words) + a
  verdict line (the seed's real check result) + two change-stating delta messages (rendered
  from the actual pristine→snapshot diff) + the follow-up. Each its own message; **no tool
  output**.
- `raw`: the seed's full conversation including all tool calls/results (verified byte-identical
  to the stored seed conversation), then the follow-up — a live resume.

Success is the lane's own #784 code checker, run on the workspace against the post-seed
snapshot. Cost = `miss + 0.1 × hit` tokens; `miss = prompt_tokens − cached_tokens` (a
double-send probe confirmed `prompt_tokens` includes cached on this gateway: 6,480 prompt with
6,464 cached on the resend). A ~550-token repeated prompt got 0 hit, a ~6.5k-token one hit
almost fully, so the gateway's prefix cache has a minimum block somewhere between; every
mission's step-1 prompt (~1.7k tokens with framing+tools) can hit.

n = 5 lanes × 2 follow-ups × 2 reps = **20 runs per arm** (10 per arm per grade), plus 5 seeds.
Token cap 5M (prompt + completion over all calls): **1,811,025 recorded** (plus ~16k smoke and
probe tokens before the recorded runs), all inside the cap.

## Results

Seeds: 5/5 ok. Cost (miss + 0.1×hit): code 16,964 · course 4,397 · health 4,370 · mail 13,045
· trip 6,704; steps 4–16; reports 20–173 words (all ≤ 200).

### By grade and arm (means per run; n = 10 per cell; 0 aborted)

| grade | arm | ok | cost | miss | hit | output | steps | tools | wall s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| same_task | raw | 10/10 | 4,694 | 2,127 | 25,664 | 3,276 | 4.9 | 4.7 | 49 |
| same_task | fresh | 10/10 | 13,704 | 10,037 | 36,666 | 7,148 | 13.2 | 17.7 | 149 |
| same_task | transcript | 10/10 | 6,574 | 5,086 | 14,874 | 3,044 | 6.1 | 8.2 | 54 |
| same_project | raw | 10/10 | 3,020 | 1,024 | 19,962 | 1,083 | 3.9 | 3.4 | 24 |
| same_project | fresh | 10/10 | 5,367 | 4,295 | 10,726 | 1,337 | 7.2 | 10.0 | 39 |
| same_project | transcript | 10/10 | 7,377 | 6,118 | 12,582 | 1,775 | 6.1 | 6.9 | 38 |

### Paired against fresh (cost ratio over the 10 complete pairs per cell)

| grade | arm | ok arm / fresh | cost ratio | steps delta | wall delta s |
|---|---|---:|---:|---:|---:|
| same_task | raw | 10 / 10 | **0.34** | −8.3 | −100 |
| same_task | transcript | 10 / 10 | **0.48** | −7.1 | −96 |
| same_project | raw | 10 / 10 | **0.56** | −3.3 | −14 |
| same_project | transcript | 10 / 10 | **1.37** | −1.1 | −1 |

Transcript-vs-fresh ratio per lane: `same_task` code 0.40 · trip 0.68 · course 0.48 · health
0.59 · mail 0.41 (all < 1); `same_project` code 1.03 · trip 1.49 · course 0.71 · health 1.43 ·
mail 3.09.

### Where the transcript's saving comes from (means over all 20 runs per arm)

| arm | mean steps | step-1 cost | later-step cost/run | later-step cached share | new tokens/later step |
|---|---:|---:|---:|---:|---:|
| raw | 4.4 | 589 | 3,268 | 0.93 | 420 |
| fresh | 10.2 | 603 | 8,932 | 0.69 | 713 |
| transcript | 6.1 | 1,159 | 5,817 | 0.73 | 871 |

The transcript's step 1 is **dearer** than fresh's (1,159 vs 603: the base+report+verdict+
deltas prefix ≈ +0.6k tokens, all miss), and its per-step cached share (0.73) is close to
fresh's (0.69). The saving comes from **all the later steps**: fewer of them (6.1 vs 10.2) and
less exploration inside them — the report spares the model re-reading what the seed already
established. This is the opposite mechanism from the no-tool case, where the whole saving is
the smaller single prompt.

### Cold-cache `raw` (inference, not a measurement)

`raw` always ran first and warm (step 1: 4,422 of 4,569 prompt tokens hit on average). If that
prefix had expired, adding 0.9 × step-1 hit to each raw run gives ≈ 8,622 on `same_task`
(0.63× fresh) and ≈ 7,052 on `same_project` (**1.31× fresh** — worse than fresh). The raw
arm's edge is cache-warmth-dependent; the transcript's is not.

## What the data supports (n = 10 per arm per grade; directions, not rates)

- On **same-task** follow-ups the transcript result carries over: replaying a tool-stripped
  transcript cost 0.48× fresh (every lane < 0.7×), with 10/10 success and ~2.3× less output
  tokens and ~2.7× less wall time than fresh.
- The saving is an **exploration** effect spread over all steps, not a cheaper first step (the
  first step is ~2× dearer than fresh's; later steps carry the whole saving).
- A raw resume is cheapest while its prefix cache is warm (0.34×/0.56×), but pays 0.1 × the
  whole seed conversation on **every** step (later-step cached share 0.93) and stores ~4× to
  ~30× more than the stripped transcript (~1.2k tokens here).

## What it does not support

- **Correctness differences**: all 60 follow-ups and all 5 seeds passed; success is at ceiling,
  so #871's "more correct" is neither confirmed nor contradicted — invisible at this n.
- **Same-project routing**: the transcript cost 1.37× fresh on average (mail 3.09×, health
  1.43×, trip 1.49×, code 1.03×, course 0.71×). The prefix inflates every step and buys little
  when the follow-up does not build on the seed's own output. n = 10 with high per-run variance;
  the sign of the mean is driven mostly by one task (mail.deadlines, whose transcript runs
  re-read much of the inbox: 12.0k/12.1k miss vs fresh 3.8k/4.1k).
- Longer seed missions: the seeds here were short (4–16 steps, ~4.6k prompt tokens at raw's
  step 1). Longer tool histories raise raw's per-step hit payment and its storage, and would
  not change the transcript arm's size (inference).
- One model (GLM-5.3), one gateway, one hit price (0.1); deltas were synthesized by the harness
  from the real workspace diff, as the Core would commit them.

## Recommended default

Keep ADR-0041's checkpoint as the tool-stripped transcript (base + deltas + inputs + reports +
verdicts) **for follow-ups on the same work**, and dispatch same-project work fresh instead of
through an existing Worker's transcript: the stripped transcript halves same-task cost with no
correctness loss, stays ~1.2k tokens regardless of tool history, and unlike a raw transcript
its advantage survives prefix-cache expiry.

## Files

Raw results: `<lane>/results.jsonl` (one line per run, `per_step` usage for every model call),
`run.log` (progress), `<lane>/seed_report.md` and `<lane>/logs/seed.json` (the seed reports and
the exact conversations the `raw` arm replayed). The 60 per-run follow-up conversations
(~2.9 MB, over the commit limit) are on disk under `<lane>/logs/` but not committed; every
number above is derivable from `results.jsonl`. Reproduce with
`python3 -m scripts.session_experiment.tool_loop --lane code … --summarize`.
