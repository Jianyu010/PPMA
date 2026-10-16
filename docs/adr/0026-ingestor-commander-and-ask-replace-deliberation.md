# ADR-0026: The Ingestor and the Commander replace Deliberation; `ask` is the one south boundary

- Status: Proposed (#305, with the strip of the legacy pipeline; drafted for the owner's review)
- Date: 2026-10-16
- On acceptance, supersedes: ADR-0017 (decomposition inside the one Deliberation), ADR-0019
  (intake and action as phases of Deliberation), ADR-0022 (the demo's temporary inference
  ladder); amends ADR-0009 (the single entry point is `EpistemicCoreV0.handle`, not
  `Deliberation.run`) and ADR-0008 (`ask` replaces the six capability ports; the ports go with
  #278 S3)
- Spec: `docs/specs/epistemic-core-v0.md` §3, §6, §8, §13–§15

## Context

ADR-0009 made `Deliberation.run(trigger, profile)` the single reasoning entry point and ADR-0019
split it into an intake phase and an action phase, each a pass over fixture or LLM adapters behind
six capability ports (`decide`, `extract`, `perceive`, `generate`, `embed`, `Harness`). The model
wrote memory operations and whole action plans and the Core only gated them, so an engine swap
changed the Core, not the model (spec §1). v0 rebuilt the Core as two modules over one call shape
and is the default since #307; the pipeline goes with #278.

## Decision

1. **Two modules, one entry point.** The **Ingestor** turns an event into surface changes in
   three stages, each one `ask`: gate (noise or digest, which categories) → extract (records
   from the event only) → jurisdiction (verbs over both surfaces); one commit per event; batch
   intake (an import session) chunks a history and runs extract and jurisdiction per chunk. The
   **Commander** wakes on an external surface change, an answer or outcome, a due plan step, an
   entry's `until` or a finished batch; one `ask` returns commands, a dispatch, plans or silence;
   per-command validation records an unknown tool as an unmet capability and issues the rest;
   plans are committed timers whose pre-approved steps run with no model call. The facade
   `EpistemicCoreV0.handle(trigger, profile)` routes every trigger to one of them and commits
   exactly once per call through the `Committer`. **Never add a second reasoning path:** add a
   `Trigger` variant, a wake kind, or a Runtime lane/profile (ADR-0009's rule, restated).
2. **One boundary south: `ask`.** Every model question is an `AskRequest` (task, instructions,
   question, labelled context blocks, attachments, tools, budget, an answer shape: text, JSON
   schema or closed options) answered by an `Agent`. Validation and the one re-ask on a malformed
   answer live behind `ask`; the Core never puts CLI flags, chat roles or model names in a
   request. Routing by task and media class is configuration in `bootstrap`. Missions run as one
   `mission.run` ask behind the unchanged `Harness` port. Route A and Route B run the same Core;
   only the agents differ.
3. **No triage in front of the Core.** The Runtime's router sorts by kind only (`user.*` to the
   interactive lane, standard types and app events to the background lane, import members to no
   lane); whether an event matters is the Ingestor's gate.
4. **Eleven fixed rules hold whatever the model answers** (spec §14): user events, answers,
   outcomes and mission reports are never noise; a `user.request` reaches the surface and gets a
   user-facing answer; an answered ask wakes the Commander; origin derives from the event's real
   source; an app's record changes only by that app or the user; replicas never leave; every
   decision, command, entry change and plug-in version is recorded with provenance; emitted
   confidence is always calibrated; a command past its deadline is never issued and an unknown
   tool is recorded; a plan's steps run only while it is active; no model failure crashes PPMA.
5. **Verification is functional** (spec §17): unit and system tests on the fake agent in
   `make check`, the same system flows live under `@pytest.mark.live`. The scenario gate
   (ADR-0021 tier 3) plays the suite's takes on the fake agent against invariants, not a golden
   trace (#278 S4).

## Consequences

- `core/deliberation.py`, `core/gate.py`, `core/pipeline/` and the legacy facade are removed
  (#278 S1); the six model ports, their adapters and the hand-written fixtures follow (S3).
- AGENTS.md §7 names `EpistemicCoreV0.handle` and `ask`; ARCHITECTURE.md §6 (action) is
  rewritten around the Commander (S5).
- The demo profile keeps its runtime (clock, director, sequencer, `/_demo`) and runs the same
  Core on `--agent fake|claude-code|openai`, optionally recorded and replayed through a cassette.
