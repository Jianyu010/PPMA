# How asks, surfaces and sessions keep the prompt cache

A record of what the code does today (#1403, part of #677): which model asks an event causes,
what surface each ask reads and how it is rendered, and how each engine turns that into cached
input tokens. It describes `main` as of 2026-10-27 (after #1381, #1391, #1401, #1640, #1641, and the decide
and jurisdiction slices #1244, #1114). Plans are not described here; open follow-ups are listed at the
end. Where this file and the code disagree, the code wins. The request format itself is in
[`epistemic-core-v0-prompts.md`](epistemic-core-v0-prompts.md).

## 1. Which asks an event causes

One event goes through the doorbell and a Runtime lane to `EpistemicCore.handle`. Every model
question is an `ask` (`src/ppma/hyper_agent/ports/ask.py`) under one task name
(`src/ppma/hyper_agent/ports/tasks.py`). Every Core ask budget names `low` reasoning effort
(`core/ingestor/prompts.py`, `core/commander/prompts.py`, #1041).

Most tasks read the surface whole only while it is small. Past a fixed token budget they read a
**slice**: entries picked by rule, with no model, by `core/ingestor/closeness.py`'s ranking, with
the entries the ask must not miss (work open on them, holders, handles the event names) first.

| task | when | surface it reads (paths under `src/ppma/core/`) | rendered how |
|---|---|---|---|
| `ingest.gate` | every app event past the deterministic filters (#952) | slice of both surfaces under `GATE_SLICE_TOKENS` = 4,000 (`ingestor/gate_slice.py`, #950); whole when smaller | plain |
| `ingest.extract` | events the gate keeps | **none**: the event alone (privacy boundary) | — |
| `ingest.intake` | a user's own words (`user.*`, #858) | both surfaces: whole up to `JURISDICTION_SLICE_TOKENS` = 32,000, else a slice (`ingestor/jurisdiction_slice.py`, #1114) | whole: stable layout; slice: plain |
| `ingest.jurisdiction` | after extract, for one event | same as intake | same as intake |
| `ingest.burst_jurisdiction` | app events that arrived together (#859) | same as intake | same as intake |
| `ingest.batch_extract` / `ingest.batch_jurisdiction` | history imports, per chunk (`ingestor/batch.py`) | none / same as intake | — / same as intake |
| `ingest.trim` | a commit that leaves the surface past its trigger (#953, #1148) | whole up to `TRIM_SLICE_TOKENS` = 16,000, else slices by category (`ingestor/trim.py`, `ingestor/trim_slices.py`) | whole: stable layout; slices: plain |
| `command.decide` | every Commander wake | external surface: whole up to `DECIDE_SLICE_TOKENS` = 32,000, else the wake's slice (`commander/decide_slice.py`, `commander/call.py`, #1244) | whole: stable layout; slice: plain |
| `command.exit_check` | an entry's `until` passed | external surface: whole up to `EXIT_SLICE_TOKENS` = 6,000, else the entry's neighbours (`commander/exit_slice.py`, `commander/exit_check.py`, #1169) | whole: stable layout; slice: plain |
| `converse.reply` | a converse turn (`facade/events.py`) | the external surface, **whole at any size** | plain (`render_surface`) |
| `mission.run` | a dispatch | its own goal and context, no surface | Workers (ADR-0041): checkpoints and an append-only transcript |

"Stable layout" applies only when the Core is wired with a `SurfaceLayouts` registry
(`bootstrap/wiring.py`, the default path); without one a whole surface renders plain too.

**Consequence of the slices.** A slice is picked for one event or wake, so it differs from ask to
ask and has no base a later ask could share; slices always render plain (the reasons are in the
docstrings of `commander/call.py:surface_part`, `ingestor/jurisdiction_slice.py:part` and
`commander/exit_check.py`). On a surface larger than 32k tokens, the stable layout therefore
serves no Ingestor or Commander ask at all: it serves small spaces, replay cassettes, tests, and
any task whose surface is under its budget. Of the tasks above, only `converse.reply` still
carries the whole surface on a large space.

## 2. How a prompt is laid out

**Instructions:** the shared preamble, then the task's framing (`core/asking.py:instructions`).
Every task's own framing comes first, so **two tasks never share a cached prefix**, even when they
carry the same surface.

**Block order** (`core/asking.py:cache_order`, #783, #804): every Core ask's context goes through
`cache_order`, a stable sort by `_PREFIX_RANK`: `CATEGORIES`, `VERBS`, `TOOLS`, `GUIDE`,
`SURFACE_EXTERNAL`, `SURFACE_INTERNAL`, then every other block in its original order (event,
records, woke-by, open work, asked, failures, filters, …), then `NOW` last. A menu-first decide
ask (#1767) carries `SURFACE_MENU_EXTERNAL` in `SURFACE_EXTERNAL`'s slot and
`SURFACE_DETAILS_EXTERNAL` in `SURFACE_INTERNAL`'s, so the two blocks stay adjacent and nothing else
moves; no ask carries both pairs, so the tie never decides anything. The question follows.
Entries render in `(first_seen, entry_id)` order (`core/surface/render.py`), so adding a later
entry leaves the earlier lines alone.

**The stable surface layout** (`core/surface/layout.py`, #1056, #1391). Every whole-surface
render marked "stable layout" in §1 goes through `SurfaceLayouts`, which holds one
`StableSurface` per `(space, surface label, task)`, in memory: empty after a restart, at most
`MAX_LAYOUTS` = 256, least recently rendered dropped first.

- **Base:** the surface exactly as rendered when the base was taken, one JSON line per entry.
- **Changes log:** after the fixed `SEPARATOR` line, a second JSON-lines list. Lines are only
  ever appended, and a later line for an id replaces every earlier one. A changed entry appends
  its new line; an entry that left the surface appends `{"id": …, "removed": true}`
  (`removal_marker`) while its old line stays in the base (#1387, #1391).
- **Rebase** (base := current surface, log cleared, output identical to `render_surface`). The
  reason is logged as `surface layout render task=… label=… reason=…` (`bootstrap/wiring.py`):
  - `first`: no base yet (a restart, or a new layout);
  - `idle`: no render for `IDLE_REBASE` = 10 minutes (an evicted layout too);
  - `left`: a departed line had shown an answered command or dispatch;
  - `settled`: open work a shown line carried, with its answer, has since settled;
  - `flush`: departed lines pass `FLUSH_SHARE` = 25% of the base's tokens;
  - `costly`: rent or buy. Re-sending the log and the departed lines has cost one rebase:
    `carried + log + dead ≥ ratio × base`, where the ratio is `PPMA_CACHE_PRICE_RATIO`
    (default `PRICE_RATIO` = 10, OpenAI's ratio; about 50 for DeepSeek). A departed entry counts
    once as dead: its old base line, never again a line of it already in the log (#1640);
  - `long_log`: the log grew larger than the base.
  A render that rebases for none of these reports `appended`.
- **Privacy (ADR-0033):** an ask's sensitivity labels must cover every line it sends. Departed
  lines stay in the base, so a stable-layout ask counts the labels of every id the layout still
  carries (`SurfaceLayouts.held`), departed ones included: in `Surfaces.held`
  (`core/ingestor/surfaces.py`, the Ingestor's whole-surface asks and an unsliced trim, which
  renders its surface before stamping its labels, so it never counts a line a rebase dropped,
  #1640), the
  Commander's decide (`core/commander/commander.py`) and a whole exit check
  (`core/commander/exit_check.py`). An engine not cleared for those labels refuses the ask, as for
  any material. A refused ask is retried from the permitted entries rendered plain, never through
  the layout (`Surfaces.part`), because the layout's base was built for what another ask could
  see; a refused whole decide through the layout stays refused (`commander/call.py`).

## 3. How each engine turns that into cache hits

### Codex CLI, `session: same` (the default, #1199)

`src/ppma/hyper_agent/adapters/agents/cli_agents.py` and `_codex_session.py`. Codex's cache key
follows its **session**. A new `codex exec --ephemeral` run is a new key, which caches only Codex's
own preamble, so a Core ask resumes a session instead (`codex exec resume`).

- **Partition** (`SessionKey`): `(space, cwd, task, model, effort, sensitivity labels,
  representation)`. An ask never resumes another space's session, or one that holds material
  labelled differently. The representation is the sorted *names* of the sections the ask renders
  (instructions, each block's label, tools) and never their content, so the full surface and the
  menu/details pair are different sessions: a menu ask cannot inherit the full surface's history
  (#1979). An ask with no known space (`ASK_SPACE`), or with attachments or history (`resumable`),
  never uses a session.
- **Stable cwd slot** (#951, #1401, #1641): Codex's preamble names the cwd. An ask that can open
  a session (sessions on, space known, `resumable`) takes the lowest free slot of **its
  partition's own** directory: the Core base name plus `CliAgent._partition`, a task slug and a
  hash of space, task, effort, labels and representation (the `SessionKey` minus its workdir; the
  model is already in the base name), with `-slot-N` for N > 0 (`_core_path`, `_acquire_core_slot`).
  Only two concurrent asks of the same partition use slot 1+, so an ask of another space, effort,
  label set, representation or task never pushes a partition off its warm slot 0; an ask that finds
  slot 0 taken and no session for its own slot logs `busy`. An ask with no space uses the shared
  Core base.
- **A resumed turn** (`resumed_turn`) sends only what changed per section: an unchanged block is
  named as unchanged; a block that grew at its end (the changes log) sends "the previous version
  minus its last ≤ `MAX_DROPPED_LINES` = 3 lines, then these lines"; anything else is sent whole.
- **Starts fresh** instead, logged as `codex session … start=fresh reason=… slot=…`
  (`SessionPolicy` defaults):
  - `none`: no session kept for the partition, including a representation this partition has not
    run yet (that format is a partition of its own, #1979);
  - `busy`: another ask of the partition holds its session, or the partition's slot 0;
  - `idle`: unused past 600 s (`idle_seconds`), or swept as idle by another partition's ask;
  - `max_turns`: 64 asks;
  - `growth`: the history grew past the first turn by `growth_ratio` = 0.5 of it;
  - `delta`: the turn's new material is ≥ `delta_ratio` = 50% of a fresh prompt;
  - `too_large`: the turn is over `MAX_INPUT_CHARS`;
  - `compacted`: Codex summarised the session, so the ask is answered again fresh.
- **Slices and sessions.** A sliced surface block differs between asks, so a resumed turn sends it
  whole; when it is most of the prompt the turn is a `delta` and the ask starts fresh. The code
  does not special-case this; it follows from the rules above.
- **Representations and sessions** (#1979). A menu reading renders
  `SURFACE_MENU_EXTERNAL`/`SURFACE_DETAILS_EXTERNAL` where the full surface rendered
  `SURFACE_EXTERNAL` (`docs/specs/epistemic-core-v0-prompts.md`), so it is a different
  representation: the first menu ask after a full-surface ask starts its own session instead of
  inheriting that history, and `menu → menu` of one compatible version keeps resuming. Neither
  decision is the `delta` rule's: both sides of `new_chars >= delta_ratio * len(prompt)` are
  functions of the *current* ask, so the shrinking direction can never reach the ratio - the menu
  prompt is a fraction of the full one and the material that changed is a fraction of the menu
  prompt.
- **Over-long prompts** (#1261): Codex takes at most `MAX_INPUT_CHARS` = 1,048,576 characters per
  turn. A fresh prompt over that is split at line ends into parts of at most `PART_CHARS` =
  1,000,000 (`split_prompt`); every part but the last asks for a bare acknowledgement
  (`part_turn`). Since the slices of §1, only a whole surface that large reaches this, which on
  the default path means `converse.reply`.
- **Context window** (#1238, #1241): sessions run with the model's largest window
  (`max_context_window`, from Codex's model list) and no auto-compaction below it.
- **Isolation:** Core asks run with `--disable plugins`: the skills list plugins inject changed
  from run to run and moved the start of the prompt.
- **Cleanup:** a retired session's rollout under `$CODEX_HOME/sessions` is deleted (`forget`), and
  every open session's when PPMA exits.
- **Usage:** Codex reports a resumed session's usage as running totals; `CodexSession.charge`
  charges each ask only its own turn.

### OpenAI-compatible URL + key

`src/ppma/hyper_agent/adapters/agents/openai_compat.py` and `llm_client.py`: one chat completion
per ask, the instructions as the system message, then any history, then the body as one user
message. **No sessions.** A provider's prefix cache (such as DeepSeek's through the csi gateway)
is keyed by content from the start of the request, so whatever bytes repeat the start of an
earlier request hit: the instructions, the stable blocks, and a whole surface's base. A sliced
surface hits up to where it first differs.

### Claude Code CLI

`src/ppma/hyper_agent/adapters/agents/claude_code.py` runs with `--no-session-persistence`: every
ask is a fresh session, with no session reuse.

## 4. What was measured

The figures below are from the owner's install on 2026-10-25, before the jurisdiction (#1114) and
decide (#1244) slices, when those tasks still read a surface of ~360k Core-counted tokens whole.
They show what the layout and session rules achieve on a whole surface; they are not today's
numbers on a large space. 30-minute windows, Codex `gpt-6-luna`:

| window (UTC) | build | asks | cached | decide asks cold | jurisdiction-type asks cold |
|---|---|---:|---:|---:|---:|
| 02:49–03:19 | #1381 (reasons logged) | 241 | 62.1% | 25 / 49 | 24 / 45 |
| 04:42–05:13 | + #1391 (removal markers) | 63 | 64.3% | 6 / 17 | 8 / 14 |
| 07:13–07:43 | + #1401 (per-task slots) | 300 | **92.1%** | **2 / 43** | **5 / 57** |

- Removal markers took `left` rebases from 23 to 0 and decide `delta` restarts from 20 to 2
  (#1387). Per-task slots left only one restart warm-up (`none`) and one `settled` rebase per task,
  with no `busy` (#1399).
- A cold whole-surface ask cost ~520–610k uncached tokens, a warm one ~2–5k. A fresh full-surface
  prompt (~1.43M characters) went as two Codex turns.
- The gate's slice changed every event: ~22k input per ask, ~55% cached by Codex's preamble.
- On DeepSeek (no sessions) ~96% was cached through the same rebases on a busy window (#1387).

Measure today's state with the same reasons in `ppma.log` (`surface layout render`, `codex
session`) and the per-ask usage line `core ask completed task=… cache_read_tokens=…`
(epistemic-core-v0-prompts.md).

`scripts/report_soak_cache.py` folds a saved `soak.log` alone into per-task input, reported
cache-read and uncached input, each task's share of the night's misses, and the night's reported
read coverage. On the 2026-10-27 18:00 UTC Nightly's 14 asks it reports 8,832 of 50,594 input
cached (17.5%), 41,762 uncached, `command.decide` 38.9% of the misses and gate plus extract 27.6%
more. It counts a task's first completed ask as cold and the rest warm, but the log has no prefix,
session or expiry identity, so that split is a proxy: a warm miss is neither proven nor ruled out,
and only a controlled run separates a cold prompt from a reused one (#1959).
`scripts/ci_cache_trial.py` is that run: three shapes — `cold`, `warm-identical` and
`warm-append` — with three independent trials each against one model on one gateway, prompts
synthetic and the report counts only. It sends nothing without `--authorize
RUN_BOUNDED_CACHE_TRIAL` and a `--max-calls` ceiling its plan fits under. The `Cache trial`
workflow (`.github/workflows/cache-trial.yml`) is how an operator runs it on the soak runner
against the soak's own gateway: a `plan` dispatch prints the 21-call plan and spends nothing, and
a live dispatch still needs the literal above.

## 5. Open follow-ups

The follow-ups the 2026-10-25 session left in #1403 are done except the last two below: #1393
(dead lines counted once, unsliced trim stamped after it renders) landed in #1640, and #1402
(slots keyed by the whole partition, only for asks with a space) in #1641.

- #1387: a DeepSeek window with real traffic.
- #677: the cost tracker this record belongs to.
