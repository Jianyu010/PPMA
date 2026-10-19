# Roster job (#786): should the dispatch roster prefer a Worker's engine?

Branch `exp/786-roster` (worktree on `main` @ 335d18a0). Probe run `d50b723ad2ba`, 2026-10-20,
gateway `http://127.0.0.1:18081/v1`, 243,896 tokens spent of the 300,000 cap.

**Question.** #855 (merged) picks one checked-in engine per dispatch by the Core's `difficulty`
judgement. ADR-0041 (proposed, commit `be2d4f02` on `origin/claude/786-worker-lifecycle-adr-afd6d8`)
partitions a Worker by engine and model and resets it when the next mission would run on a
different one (ADR-0041:197–199). Should the roster prefer the Worker's engine to avoid that
reset? Part A reads the #855 code; Part B measures whether a model switch loses the cache
anyway; Part C proposes the rule.

---

## Part A — the #855 roster as merged

### The Core's judgement (no engine names)

- The Commander's dispatch answer carries `difficulty: easy|medium|hard`, tolerantly: anything
  unreadable is `medium` (`_difficulty`, src/ppma/core/commander/answers.py:47–49; the field with
  its tolerant JSON schema, answers.py:84–91).
- The decide prompt defines it: "`easy` is one small well-defined change, `hard` is open-ended,
  multi-step or needs judgment" (src/ppma/core/commander/prompts.py:63–64).
- `assemble` copies `answered.difficulty` into the `DispatchRequest`
  (src/ppma/core/commander/assemble.py:528); the decision record keeps it
  (src/ppma/core/decisions.py:105) and the dispatch record round-trips it tolerantly, unknown →
  `medium` (src/ppma/core/records.py:197, 208–231).
- The Runtime puts it on the envelope (src/ppma/runtime/dispatches.py:126);
  `DispatchEnvelope.difficulty` defaults to `medium` and is documented "Never names an engine or
  vendor" (src/ppma/hyper_agent/ports/harness.py:57–60).

### The selection function — `choose(candidates, difficulty, sensitivity)`

All in src/ppma/hyper_agent/adapters/harnesses/roster.py:92–131. Deterministic (no time, no
randomness, no load balancing; docstring roster.py:102):

1. **Level.** `difficulty` if it is `easy|medium|hard`, else `medium` (roster.py:104 — defense in
   depth behind the Core's own normalization).
2. **Labels.** the envelope's `sensitivity`, or every sensitive label (`health`, `financial`,
   `personal`) when `None` — unstamped fails closed (roster.py:105;
   src/ppma/hyper_agent/ports/trust.py:19–20, 63–64).
3. **Usable filter.** a candidate survives only if `checked_in` **and** `available` **and**
   `not trust.missing(labels)` **and** its kind is one of `claude-code`, `codex`, `opencode`
   (CLI_KINDS, roster.py:34) or `openai` (roster.py:106–113). Trust is the existing
   `EngineTrust` check, never reimplemented (roster.py:5–7; ADR-0028 Am. 2,
   docs/adr/0028-hyperagent-scope-ports-and-failures.md:130–140).
4. **Order.** sort by `(0, rank in _CLI_ORDER[level])` for a workspace-capable CLI, `(1, 0)`
   otherwise (roster.py:114–122). So: every workspace-capable CLI before every `openai` slot
   (openai slots are `workspace=False`); among the CLIs, `hard`/`medium` prefer
   claude-code → codex → opencode, `easy` the reverse (roster.py:40–44). The sort is stable, so
   equal keys keep source order — with two `openai` slots configured, `main` precedes `system1`
   (source order in `EngineManager._dispatch_base`, src/ppma/bootstrap/engine_runtime.py:581–620)
   (inference from stable sort + source order; the pair is not directly tested).
5. **Pick.** the first of the ranked list (roster.py:123–125); nothing usable → `None` → the
   fallback harness, today's `AskHarness` over the main agent (roster.py:220–221;
   src/ppma/bootstrap/__init__.py:673), so a roster with nothing checked in changes nothing.
6. **Model** (`_model_for`, roster.py:134–140): claude-code → the owner's `--agent-model` pin
   wins, else the difficulty alias `easy=haiku, medium=sonnet, hard=opus` (roster.py:47–48);
   opencode → by name markers (`easy`: flash/mini/lite/haiku/small, `hard`: pro/max/opus/plus/
   large; else the first listed model, roster.py:143–152, roster.py:50–52); codex and openai keep
   their configured model.
7. **Effort.** `easy=low, medium=medium, hard=high` (roster.py:37–38, 130), pinned on every ask
   of the mission by `EffortAgent` (roster.py:162–177).

### What is recorded

The choice becomes the engine string `<kind>[:<model>] effort=<e>` (`engine_of`,
roster.py:155–159), stamped on the result (`replace(result, engine=…)`, roster.py:226;
`DispatchResult.engine`, ports/harness.py:99–101) and surfaced in the dispatch's bounded
diagnostics (src/ppma/core/dispatch_diagnostics.py:43); the provenance names the agent that
answered (roster.py:14–15). The roster itself persists nothing: engines.json keeps only
check-in booleans.

### The candidates and the check-in (engines.json)

- Source: `EngineManager` (src/ppma/bootstrap/engine_runtime.py). CLIs are detected by their
  executable (engine_runtime.py:581–585; CLI_KINDS :68); a CLI kind configured in a slot carries
  that slot's model (except claude-code) and pinned trust, a merely detected one the install
  default (engine_runtime.py:586–595); every slot configured as `openai` is a candidate with its
  own agent behind its trust check (engine_runtime.py:605–620; roster.py:256–258).
- Check-in: the owner checks agents in or out (`GET`/`PUT /_local/engines/dispatch`, owner-only;
  src/ppma/api/engine_settings.py:118–124; tests/hyper_agent/test_dispatch_roster.py:287),
  persisted as booleans only under `"dispatch"` in `~/.config/ppma/engines.json`
  (engine_runtime.py:13–15, 67, `_persist` :541–555). A check-in applies to the next dispatch
  without a restart: the roster is read per run (roster.py:212–218; engine_runtime.py:646–649).
- Availability: the mission-sandbox problem gate (engine_runtime.py:689–700) and CLI login /
  opencode-model probes refreshed at most every 300 s, non-generating (engine_runtime.py:75–77,
  646–681).
- `--agent claude-code` with no engine manager: the CLI is the one dispatch agent, checked in
  implicitly and never persisted (`CheckedInClaude`, src/ppma/bootstrap/wiring.py:355–378;
  bootstrap/__init__.py:681–702). The roster harness is wired for live inference only — record
  and replay keep `AskHarness` so cassettes see the mission ask (bootstrap/__init__.py:650–671).

### Where a "preferred engine" input can enter

Invariant: no engine/model/vendor names in `ppma.core` (roster.py:3–4;
ports/harness.py:59–60). The clean entry is an **opaque pass-through**, the same string the
roster itself produced:

- `DispatchEnvelope` gains `preferred_engine: str | None = None` — documented as the engine
  string recorded on this work's last dispatch result, "never interpreted, never written, by the
  Core". A shared-port change under ADR-0028 decision 2 (conformance kit updated with it).
- `choose(candidates, difficulty, sensitivity, preferred_engine=None)` grows the preference and
  the tier comparison beside `_CLI_ORDER`/`_CLAUDE_MODELS` (roster.py) — engine knowledge stays
  in HyperAgent, where ADR-0028 decision 4's "the Core says what, HyperAgent says how" puts it.
- Core side: Worker routing (ADR-0041 point 4, deterministic Core code) copies the partition's
  engine string into the dispatch record as one more opaque field of `DispatchRequest`
  (core/records.py:186–235, filled beside `difficulty` in commander/assemble.py:515–530), and
  runtime/dispatches.py:115–127 copies it onto the envelope. The Core already relays
  HyperAgent-produced engine strings today (`result.engine` → dispatch_diagnostics.py:43,
  `provenance.model`), so this adds no new status for the invariant: core writes no engine name,
  it hands over data the roster recorded.

Rejected alternatives: naming an engine in the Commander's prompt or answer (breaks the
invariant and re-introduces engine knowledge into the Core); tier logic in the Core (engine
knowledge outside HyperAgent); the Runtime resolving the Worker itself (Worker records are Core
state, ADR-0041 point 1).

---

## Part B — probe: is a cached prefix shared across models?

**Method** (`scripts/session_experiment/cross_model_cache.py`, call/retry/usage parsing after
`scripts/session_experiment/delta_layers.py` on `origin/test/784-session-experiment`):

- Models `GLM-5.3`, `GLM-5.3-Flash`, `GLM-5.2` (case-sensitive; all listed by `/v1/models`).
- Each call: two `user` messages — an ~8k-token "committed memory" prefix (nonce first line,
  then 287 fact lines in the delta_layers.py style) and `Reply with exactly: OK`;
  `max_tokens=32`. A calibration call (80 lines, 2,218 prompt tokens, GLM-5.3) sized the prefix
  at 27.7 tokens/line; every call landed at 8,006–8,057 prompt tokens.
- Per directed pair (A,B): prime A with a fresh prefix, then immediately call B with
  **byte-identical messages** (gap 0.0 s, ≪ 60 s), reading B's cached tokens. 3 distinct
  prefixes per direction; directions: 5.3→5.3-Flash, 5.3→5.2, 5.3-Flash→5.3, 5.2→5.3.
- Positive controls: a same-model prime→repeat per model (1 prefix each). Every prefix carries a
  run-unique nonce, so nothing shares cache across prefixes, runs or earlier experiments.
- Cached tokens from `usage.prompt_tokens_details.cached_tokens`, fallback
  `usage.prompt_cache_hit_tokens`; which field answered (and whether any did) is recorded — an
  absent field is "unreported", not zero. Token cap 300,000 enforced before every call; spent:
  243,896 (prompt + completion, 31 calls). Raw rows: `cross_model_cache.jsonl`.

**Results** (cached tokens on the second call of each pair; prime size = its prompt tokens):

| pair | n | prime prompt | second call cached | cached reported? |
|---|---|---|---|---|
| GLM-5.3 → GLM-5.3 (control) | 1 | 8,013 | **8,000** | yes |
| GLM-5.3-Flash → GLM-5.3-Flash (control) | 1 | 8,025 | **8,000** | yes |
| GLM-5.2 → GLM-5.2 (control) | 1 | 8,007 | **0** | yes (field present, 0) |
| GLM-5.3 → GLM-5.3-Flash | 3 | 8,017 / 8,049 / 8,025 | 0 / 0 / 0 | yes |
| GLM-5.3 → GLM-5.2 | 3 | 8,057 / 8,028 / 8,044 | 0 / 0 / 0 | absent / absent / yes (0) |
| GLM-5.3-Flash → GLM-5.3 | 3 | 8,033 / 8,036 / 8,035 | 0 / 0 / 0 | yes |
| GLM-5.2 → GLM-5.3 | 3 | 8,035 ×3 | 0 / 0 / 0 | yes |

**What the data supports.** On this gateway, within 60 s and on identical content, the prefix
cache does not cross models: 0 of 12 cross calls reported a single cached token, while same-model
repeats cached 8,000 of ~8,01x/8,02x prompt tokens on both GLM-5.3 and GLM-5.3-Flash. The cache
is per-model even inside the GLM-5.3 family. GLM-5.2 cached 0 even on its own repeat (n=1) and
sometimes omits the field entirely — on this deployment it appears to have no effective prefix
cache; anything moving to or from GLM-5.2 pays full price on every call.

**What it does not support.** Not a rate for other models, gateways or days (n=3 per direction,
one gateway, 2026-10-20; DeepSeek/Qwen/kimi untested — the cap went to the four GLM pairs). The
GLM-5.2 "no same-model cache" reading rests on n=1 (direction, not a rate). Two gateway aliases
hiding the same weights could share a cache (inference; untested). Nothing here measures output
quality or price — only input-cache sharing; completion tokens were 2–34 per call and are in the
raw rows.

---

## Part C — the decision

**Cost of a reset** (switching engine/model between two dispatches on one Worker): one full miss
of a new base — ~7–8k tokens at full price (#871's measurement; Part B shows the switch buys
back nothing: 0/12 cross-model hits, and GLM-5.2 never caches) — plus the handoff note: a trust
generation change always drops it, and a pure model change leaves it to rule 13's label call
(ADR-0041:197–200); the note is most of what made a fresh session cheap (fresh + note = 0.44×
fresh on the same task, #784).

**Cost of staying:** an engine costlier per token than the difficulty's pick (an easy input on a
big engine) — never a weaker one, if the rule holds a tier floor. With the base cached at 0.1×
(measured on 5.3/Flash above and in the shared brief), staying on an engine X× the per-token
price of the difficulty's pick matches one re-base's input-equivalents only at X ≈ 10
(8,000 × 0.1 × 10 = 8,000) (inference, arithmetic on an 8k base). The owner's check-in already
bounds that: an engine too expensive to use this way can be checked out, and the preference
never overrides it.

**Proposed rule** (ADR-0041 amendment; mechanism in the roster):

> A dispatch routed to a live Worker (ADR-0041 point 4) prefers that Worker's partition engine —
> **kind and model; effort excluded** (effort always follows the new dispatch's difficulty,
> `EffortAgent`, roster.py:162–177) — when all hold:
> 1. it is **checked in** (the engines.json boolean; the owner's lever, never overridden);
> 2. it is **available** (login/sandbox probes);
> 3. its `EngineTrust` **clears the dispatch's sensitivity labels** (roster.py:106–113, never
>    weakened);
> 4. its **trust generation is unchanged** (ADR-0041:198–200 — a change drops the note anyway);
> 5. its (workspace capability, kind, model) is **at or above the difficulty's tier** in the
>    roster's own tables (`_CLI_ORDER`, `_CLAUDE_MODELS`, the opencode markers): never a lower
>    kind, never a lower model tier than the difficulty asks — a hard dispatch is never
>    downgraded to keep a Worker — and a dispatch whose `tool_scope` needs a workspace keeps a
>    workspace-capable engine.
>
> Otherwise the roster picks exactly as today (roster.py:92–131) and the Worker resets per
> ADR-0041:191–200 (reason: model).

Pinning the **model**, not just the kind, matters as much as the kind itself: the roster's
difficulty→model mapping (haiku/sonnet/opus; flash/pro markers) would otherwise re-partition a
Worker between easy and medium follow-ups on the same work even when the engine kind never
changes (inference from roster.py:47–52 + ADR-0041:75, 124–125 — the partition names engine and
model).

**Where it lives.**

- Semantics: an ADR-0041 amendment — its open-questions list already asks this
  (ADR-0041:268–269); the reset reason "model" and the `/_local/status` resets-by-reason counter
  (ADR-0041:234) already exist to observe it.
- Mechanism: `DispatchEnvelope.preferred_engine: str | None` (opaque pass-through, Part A) +
  `choose(..., preferred_engine=None)` in roster.py with the tier tables.
- Core side: Worker routing copies the partition's engine string into the `DispatchRequest`
  (records.py:186–235, assemble.py:515–530); the Runtime copies it onto the envelope
  (dispatches.py:115–127). No engine name is written or interpreted in `ppma.core`.
- Recording: whether the preference held sits next to `engine` in the dispatch record/diagnostics
  (dispatch_diagnostics.py:43), so a reset caused by a preference miss is explainable.

**Recommended default (one sentence).** Yes — amend ADR-0041 so a dispatch on a live Worker
prefers that Worker's engine (kind and model) whenever it is checked in, available,
trust-cleared, trust-generation-stable and at or above the difficulty's tier, because Part B
shows a model switch recovers none of the base (0/12 cross-model hits; a ~7–8k-token full miss,
#871) while the tier floor keeps quality and the owner's check-in keeps price.
