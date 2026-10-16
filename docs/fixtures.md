# Hand-written inference fixtures

> **Legacy, unreachable.** These fixtures answered the legacy pipeline's model ports, removed
> with #278 S1 (`--core legacy`, `--inference builtin` and `--inference-fixtures` are gone). The
> adapters (`hyper_agent/adapters/models/demo`, `adapters/replay/fixtures.py`) and this file go
> with S3 (`docs/plans/2026-10-16-main-swap.md`). Record/replay of a real agent is the cassette:
> `ppma serve --profile demo --agent openai --inference record --cassette take.json`.

For suite authors, use the version-1 JSON format in
[`examples/demo-fixtures.json`](../examples/demo-fixtures.json). Each fixture has a readable
`id`, `scenario`, `beat`, south `port`, `task`, `trigger`, `inputs`, and typed `response`. No SHA256 keys
are required. Hash-keyed cassettes remain available for automated live-call recording.

`beat` groups fixtures for humans. It never drives matching or causes a PPMA command.
Matching requires the actual task, trigger, and inputs. Objects match recursively as exact
subsets; arrays match exactly, values match exactly, and `true` does not match `1`.
Missing matches raise `ReplayMiss`; ambiguous matches raise `ReplayConflict`, even if one
selector is more specific. Invalid responses, duplicate ids, and unknown fields are rejected.
Dates and identifiers are never silently removed. Authors may omit incidental object fields
from their selectors, while retaining all facts necessary to justify their inference.

The response schema is the existing south port payload in `hyper_agent/adapters/replay/cassette.py`:
`decide` has value/probabilities/calibrated/provenance; `extract` has
value/confidence/calibrated/provenance and a fixture-level `schema_name`; `generate` has
text/usage/provenance and optional method/chunks; `perceive` has text/
confidence/calibrated/provenance; `harness` has outcome/report/evidence/artifacts/
proposed_delta/usage/provenance. A harness result is still a proposal reviewed by the Core.

Use `FixtureStore.open(path)` with the existing `ReplayDecider`, `ReplayExtractor`,
`ReplayGenerator`, `ReplayPerceiver`, or `ReplayHarness`. Supply an explicit semantic key
function using `fixture_request(task=..., trigger=..., inputs=...)`. This lets the adapter
present domain inputs clearly rather than requiring authors to reconstruct a full prompt.
For example, an adapter whose state already contains semantic JSON can wire:

```python
import json
from pathlib import Path
from ppma.hyper_agent.adapters.replay.fixtures import FixtureStore, fixture_request
from ppma.hyper_agent.adapters.models.replay import ReplayDecider


def key(request):
    context = json.loads(request.state)
    return fixture_request(
        task=request.task,
        trigger=context["trigger"],
        inputs=context["inputs"],
    )


adapter = ReplayDecider(FixtureStore.open(Path("examples/demo-fixtures.json")), key=key)
```

For the checked-in example, task is `surface.command`, trigger is
`{"type":"diet.meal_logged","source_app":"diet"}`, and inputs include
`{"over_target_count_this_week":3}`. A count of two deliberately misses. The response is
inference, never an app-facing command envelope. A hand-written calibrated fixture must be
declared and attributed as such; replay preserves the flag and cannot upgrade raw model
confidence. Tests execute this example's structure with the actual replay port wrapper.

Use the full CLI example in `examples/request-fixtures.json` to exercise `user.request`
through intake, action and command scoring. It contains no request hashes or literal dates:

```sh
ppma serve --profile demo --demo-epoch 2026-10-13 \
  --suite-guide /path/to/ppma-health-suite/guide/health.md \
  --inference-fixtures examples/request-fixtures.json
```

This small pack covers the request example, rather than the entire health scenario. Uncovered
calls fail explicitly. Omitting `--inference-fixtures` uses the declared built-in hand-written
health inference adapters, whose provenance is `builtin:demo-health`; a suite-authored pack keeps
its own `adapter` label. Each issued command's decision basis names the `decide` call that scored
it (`model`, note `surface.command: …`), and the command record keeps it as `scored_by`. A production provider or full suite pack can replace them at the ports.

The built-in health watch still runs a bounded review every 12 sim-hours, but a `ui.deliver_brief`
surfaces only when the findings change (a new observation or episode); a same-finding re-check
completes quietly, and the window's all-clear is separate. Only a successfully reviewed run
establishes the prior finding set: a failed, timed-out or rejected review never makes the next run
quiet on its own. Tennis invite drafts name each invitee's own 90-minute match inside the authorized
3 h block, and the scope gate pairs each draft's recipient with that recipient's own match label, so
a swapped or omitted time is rejected before issuance.

Each author entry has a `scenario` namespace (default `shared`) and `beat` name. Callers may
select a namespace and beat with `fixture_request(..., scenario="s2", beat="wake")`; the actual
trigger and stable inputs must still match. Demo inference uses actual state across the entire
pack, so director beat labels never grant permission or bypass input checks. Ambiguous entries
need disjoint semantic selectors or an explicitly selected namespace.

Times use `@today`, `@today+P2DT7H`, `@today-P42D+PT6H`, or
`@date(today+P79D)`. `today` is UTC midnight of `--demo-epoch` / `PPMA_DEMO_EPOCH`,
shared with the suite's `scenarios/epoch.toml` (default 2026-10-13). Signed ISO durations support
days, hours, minutes and seconds. These expressions work in trigger/input selectors and
responses, including provenance, deadlines and nested command arguments. Shifting the configured
epoch shifts both matching and response times; replay does not silently remove timestamps.
Offsets are normalized when comparing timestamp values.

Whole-value references such as `${inputs.event.id}`, `${inputs.event.payload}` and
`${inputs.commands}` copy actual JSON from the request. They are not code or expressions.
They let authors preserve take-specific IDs and app quantities without knowing them in advance.
For generation responses, `text_json` accepts a JSON object instead of an escaped `text` string;
templates and relative dates are resolved before encoding it. Never include both fields.

Actual demo tasks and semantic inputs:

| Port / task | Inputs available to selectors and templates |
|---|---|
| decide / `runtime.triage` | The actual event envelope; options and question |
| extract / `memory.interpret` | `event`, committed `memory`, `hubs`, `state_records`, manifests, guide and clock; `schema_name: IntakePlan` |
| generate / `surface.action` | Committed context and diff; derived `over_target_count_this_week` and source-keyed `goals`; the fixed `standard_commands` vocabulary (the contract's `Kind.COMMAND` types, PPMA#220); `method: generate` |
| extract / `surface.action_plan` | The generated JSON proposal; `schema_name: ActionPlan` |
| decide / `surface.command` | Current context plus `candidate`; options `issue` / `withhold` |
| harness / `dispatch.run` | Goal, read-only context map, and tool scope; trigger kind `dispatch` |

An action-plan command (`ToolCandidate`) and dispatch (`DispatchCandidate`) accept an optional
`sources` list naming the memory items the proposal relied on (PPMA#115). The Core resolves each id
against the space's current memory and records one `{"kind": "memory", "ref": "<statement_id>"}`
basis ref per distinct live item of the commands it actually issues — after the Gate and the
deadline filter, so a withheld command is never cited — placed right after the `state` refs.
An id that is not a live statement in this space is dropped and never recorded; the command still
issues. The ref is exactly the `statement_id` the same take's `/_demo/ledger` `memory` entries carry.

The first proposal was posted on
[PPMA#54](https://github.com/Jianyu010/PPMA/issues/54#issuecomment-6110275348).

The built-in demo inference's hand-written rules (what `builtin:demo-health` decides, for every beat)
are inventoried in [`specs/demo-inference-rules.md`](specs/demo-inference-rules.md) (PPMA#106). That
file is also the acceptance list the LLM path must reach (PPMA#79).
## Inference modes: builtin, llm, record, replay

`ppma serve --profile demo` picks how the south ports answer with `--inference` (default
`builtin` = the built-in hand-written health inference, described above; `fake` is unchanged):

| `--inference` | What runs |
|---|---|
| `builtin` | The declared built-in fixtures in `hyper_agent/adapters/models/demo/` (`builtin:demo-health`) or a suite pack via `--inference-fixtures`. |
| `llm` | One OpenAI-compatible model answers `extract`, `generate`, `decide` and the `Harness` live. |
| `record` | The same live model, wrapped by the existing replay adapters in record mode; answers are appended to the cassette at `--cassette PATH`. |
| `replay` | The cassette only. The LLM client is never constructed; a miss is a loud ERROR (`replay miss: task=<task>`). |

`--cassette PATH` is required for `record` and `replay`; `--inference` other than `builtin`
cannot be combined with `--inference-fixtures`. Record and replay key each entry by the exact
request content (the replay wrappers' default request keys), not by the fixture selectors, so a
take replays when its inputs — the epoch and the presenter's inputs — match the recording. In
record mode a key already in the cassette is answered from it, so a take replays exactly and
repeated questions cost no model call.

`--settle-timeout SECONDS` (float > 0, demo only) bounds how long a `/_demo/clock` move waits for
the work it woke; the default is 5 s for `builtin`/`replay` and 600 s for `llm`/`record`, so a live
take (one trigger is several model calls) is not cut short.

`--intake-batch-size N` (int >= 1, demo only) groups the sequencer's held events into batches of up
to `N` of the same space; each batch makes one `memory.interpret` call over the bounded context plus
all its events, and one action pass then reviews the surface changes the batch produced. It defaults
to 1 for `builtin` (one event at a time, byte-identical to the fixture path) and 25 for
`llm`/`record`/`replay`; `--intake-batch-size 1` restores per-event intake. `user.*` messages are
always processed alone.

The LLM client is a small OpenAI-compatible `POST {base_url}/chat/completions` built on the
standard library only. Configuration comes from the environment (see `.env.example`):

- `PPMA_LLM_BASE_URL` — required for `llm`/`record`; a clear error if missing.
- `PPMA_LLM_API_KEY` — optional; sent as `Authorization: Bearer <key>` only when set.
- `PPMA_LLM_MODEL` — default `DeepSeek-V4.1-Flash`.
- `PPMA_LLM_TIMEOUT` — seconds, default `300`.

Transport failures — timeouts, connection errors, HTTP 429 and 5xx — are classified as
**transient**: the Runtime lane retries them with bounded backoff (PPMA#109). On the LLM-adapter
modes (`llm`/`record`/`replay`) the lanes retry up to 6 attempts over about two minutes (waits of
4, 8, 16, 32 and 64 s), long enough for the model's ssh tunnel to reconnect after a short network
drop (PPMA#200). Every other failure (other HTTP 4xx, malformed JSON, an answer with no choices or
text) is **permanent** and recorded as such.

How the endpoint is reached (direct, behind a proxy, over a port forward) is deployment
configuration; PPMA only needs the base URL, and a key only if the endpoint wants one:

```sh
# PPMA_LLM_BASE_URL=https://llm.example/v1
```

Calibration for the LLM take is suite config, not core code: `--calibration PATH` loads a TOML
file with `default = <float>` and a `[per_type]` table of `"<command type>" = <float>` into the
`FixedCalibrator`; any value outside `[0, 1]` is a startup error. Without the flag the existing
default is used (ADR-0013).

A whole live take is recorded into a cassette; the showing replays that cassette with
`--inference replay --cassette PATH` (no live model calls in the meeting). Presenter inputs must
match the recording exactly.

## Resume a take

`--take-dir DIR` (demo only) keeps a take's durable state in `DIR/take.sqlite` plus its sandbox
and the demo clock in `DIR/clock.json`, instead of a fresh temp directory. `DIR` is created if
missing (mode `0700`). Without `--resume`, an existing `DIR/take.sqlite` is a startup error ("take
dir not empty; use --resume or a new dir"), and any other non-empty directory is refused as "not a
take dir", so a fresh take never silently reuses or clobbers unrelated data:

```sh
ppma serve --profile demo --take-dir .data/ppma-take
```

After every `/_demo/clock` move and every `/_demo/reset`, PPMA writes `DIR/clock.json` atomically
as `{"now": "<ISO UTC>"}`. `--resume` reopens the store and starts the demo clock where
`clock.json` left it, continues deterministic ids past the largest id already stored (message,
decision, statement, command and dispatch ids), and runs the normal restart recovery (scheduler
and sequencer over the existing store). It requires both `take.sqlite` and `clock.json`, and
errors when either is missing:

```sh
ppma serve --profile demo --take-dir .data/ppma-take --resume
```

`POST /_demo/reset` on a resumed take starts a fresh take at the same path, clears only the take's
own store, clock and sandbox workspaces (never `DIR` itself or unrelated entries), and rewrites
`clock.json`, so a restart resumes the fresh take. Each reset carries the take's id high-water mark
forward, so the fresh take's ids still sort after every id any earlier take issued. `--take-dir`/
`--resume` are rejected by any other profile. `/_demo/ledger` is the in-memory diagnostic tap and
restarts at head 0 after a resume; the durable ledger is in `take.sqlite`.
