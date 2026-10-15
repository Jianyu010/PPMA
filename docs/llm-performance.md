# LLM task budgets and performance (#263)

The adapter previously left thinking and completion length to the provider. A small JSON answer
could therefore consume thousands of hidden reasoning tokens. The default task policy now limits
that work without introducing suite rules into the Core.

| Task | Effort | Completion token cap |
|---|---|---|
| `memory.interpret` (including batches) | none | 8192 |
| `surface.action_plan` | none | 4096 |
| `surface.command` | none | 512 |
| `runtime.triage` | none | 256 |
| surface.action | none | 4096 |
| dispatch.run, converse.reply | low | 4096 |
| Other tasks | none | 4096 |

Caps cover the provider's total completion allocation, including hidden reasoning. A smaller
request/envelope cap wins. A `finish_reason: length` answer fails explicitly instead of accepting
truncated prose or retrying without the cap. Schema retries retain the policy and sum usage.
The existing single transient transport retry remains; this does not implement #154's pools or
#157's deadline and rate-limit scheduler.
Each transport attempt also has an async wall timeout. The stdlib response reader checks a total
deadline between chunks so provider whitespace keepalives cannot extend a response indefinitely.
Cancelling a thread-backed call cannot recover usage the provider has not returned; it is counted
as an attempted call with unknown tokens, rather than as free work.

## Provider configuration

`PPMA_LLM_POLICY` optionally points at a TOML file; see `examples/llm-policy.toml`. Unlisted tasks
retain the built-in policies. Each listed task supplies `effort` and `max_tokens` (omitted fields
use `TaskPolicy` defaults). Invalid fields, nonpositive caps or unsupported styles fail startup.

`reasoning_style = "auto"` recognizes DeepSeek in the configured model name and otherwise omits
reasoning fields for compatibility. Explicit styles are `deepseek`, `effort` and `omit`.
DeepSeek sends `thinking.type=disabled` for `none`, with no conflicting `reasoning_effort`;
The remaining low-effort tasks send `thinking.type=enabled` and `reasoning_effort=low`. These are the
[provider's documented controls](https://api-docs.deepseek.com/guides/thinking_mode/).
`effort` sends only `reasoning_effort`; `omit` sends neither field. Output caps always apply.
Gateway/model aliases that hide the provider must select a style explicitly. No retry silently
drops these controls on an unsupported endpoint.

For the official DeepSeek endpoint, configure `PPMA_LLM_BASE_URL=https://api.deepseek.com` and
`PPMA_LLM_MODEL=deepseek-flash`, plus `PPMA_LLM_API_KEY` in the environment. The existing default
`DeepSeek-V4.1-Flash` is the rehearsal gateway's model alias, not an official endpoint model ID.
No credentials belong in committed files.

## What is measured

Each physical HTTP attempt emits a task-local `ModelCall` observation. Successful responses carry
input/output tokens and, when supplied, `completion_tokens_details.reasoning_tokens` (or the
provider's top-level `reasoning_tokens`). Reasoning is a subset of output tokens, never added to
output a second time. Missing reasoning is `null`; missing usage is visible as a gap between
`calls` and `reported_calls`. Failed transport attempts count as calls with unknown usage.
HTTP wall time uses a monotonic clock. The observations contain no prompts, keys or reasoning text.

`Extraction` and `Decision` now carry usage like `Generation` and `DispatchResult`. Schema retries
sum their responses. New cassettes preserve these fields, including streams; older cassettes load
with unknown usage. Replayed work never counts as a live HTTP call or a live latency sample.
Deliberation records each observed call in the decision basis as `model_usage`, including scores
that withhold a command. Failed triggers still appear through the existing failure path; their
attempts remain counted in the demo metrics even if no model proposal commits.

`GET /_demo/status` adds `metrics`: `take`, `current_beat` and `beats`. Counters survive the recent
activity window and reset with the take. Each trigger activity has `model_calls`. Dispatch tasks
inherit the originating trigger's observer; concurrent spaces have independent counters.

For each measurement:

- `calls`, `reported_calls`, `input_tokens`, `output_tokens`, `reasoning_tokens`, `cost_usd` and
  `wall_seconds` describe live work; cost stays zero until a provider price is configured elsewhere.
- `wall_seconds` is summed request time (parallel calls overlap), **not** end-to-end beat latency.
- `elapsed_seconds` measures the wall span. A closed beat stops at its end marker; the take spans
  the first observed work/marker through the latest completed trigger or beat, including gaps
  between beats. Active work continues the span. `complete` means that span is closed for now.
- `slow_calls` counts requests over the proposed 10-second target; `max_call_seconds` exposes
  the worst request. `failures` counts HTTP/transport, cancellation, invalid-response or truncation
  observations; schema validation failures are visible through additional calls.
- `tasks` breaks the same totals down by task. `replay_hits` and `recorded_usage` describe replay
  separately. `recorded_usage.calls=0` on a legacy cassette means unknown, not free inference.

## Measuring S1

The suite director can bracket a beat with the demo-only endpoint below. Start before the beat's
clock move and app input; deliver app outboxes and drain PPMA before ending. A busy marker returns
409. Repeated attempts need distinct names. The existing suite director does not yet emit these
markers automatically; without them, PPMA groups work by the trigger's simulated clock instant
(`clock:<ISO instant>`). This is a fallback diagnostic, not a named S1 beat acceptance report.

```sh
curl -fsS -H 'Content-Type: application/json' -d \
  '{"name":"s1:history","phase":"start","budget_seconds":300}' \
  http://127.0.0.1:8765/_demo/beat
# Play the history beat through the apps, then finish the director's quiesce/drain barrier.
curl -fsS -H 'Content-Type: application/json' -d \
  '{"name":"s1:history","phase":"end"}' http://127.0.0.1:8765/_demo/beat
curl -fsS http://127.0.0.1:8765/_demo/status > take-metrics.json
```

Use `budget_seconds=120` for lunch. Check outcomes and the ledger's invariant properties as well as
speed: a fast refusal or timed-out trigger is not successful acceptance. Include the photo upload
and notice delivery in lunch's wall span. Neither fixture timing nor replay establishes live speed.
Use the same policy in a perturbed world before accepting a quality/latency tradeoff (#261).

If the gateway ignores the switch, reports no reasoning usage, or the take still exceeds budget,
retain the measured report and track the remaining gap on #263. Call amplification remains in
#225/#251/#254, decay calls in #196, context size in #204/#258/#260. No claim that the 10-second,
2-minute and 5-minute targets are met follows merely from these defaults or from offline tests.

## Live follow-up: bounded batch proposals and tool schemas

Live S1 verification found that low-effort surface reviews could exhaust 4096 tokens on hidden
reasoning. Surface action reviews now disable thinking by default; policy overrides remain
available. This changes model behavior and requires outcome checks, including a perturbed world,
before quality acceptance.

Batched live intake omits operation provenance and observation source/observed_at that admission
unconditionally replaces. A call-local schema uses event indexes on the model wire and restores
actual event ids and metadata before ordinary typed validation. Episode source/occurrence_id
defaults match existing admission defaults. Semantic claim data, operation types, confidence and
authority checks remain intact; the memory kernel still requires full provenance. Invalid wire
indexes are rejected. Full-context built-in inference retains its original schema.

Action-plan extraction receives the review together with registered manifests, the clock and the
selected hubs. Both review and extraction also receive standard command schemas derived from the
north contract, including ui.notify. Standard commands do not need to be redeclared as app
tools. The model must preserve meaningful query results and review unfinished guide procedures;
a quiet drain after query-only commands does not establish photo-to-notice acceptance.

Compact JSON, omitted defaults and short claim labels reduce serialization without dropping
events or operations. LLM request framing and bounded batch schemas change cassette request
keys: old recordings are not timing evidence for the new path and must be recorded again. These
internal changes do not alter the north contract.
