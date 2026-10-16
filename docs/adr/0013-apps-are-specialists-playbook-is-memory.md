# ADR-0013: Apps are domain specialists; the cross-app playbook is memory

- Status: Accepted; amended by ADR-0025 (categories and verbs are extension-only plug-ins) (2026-10-16)
- Date: 2026-10-09
- Refines: ADR-0004 (its domain-logic bullet)
- Resolves: AGENTS.md §15 "where domain modules live"

## Context
Cross-app behaviour (a meal photo leads to evening runs in the calendar) needs knowledge of how
apps relate. We considered a PPMA domain module (`src/ppma/domains/health/`) and a code plugin
shipped by the suite. Both put domain computation in or next to the core, and the plugin would
publish a second API. PPMA's job is management: memory, state, relations, decisions, commands.

## Decision
1. **Apps are the domain specialists.** Domain computation (kcal from a photo, kcal burned, pace,
   weight projection, free slots, anomaly detection) lives in apps. They expose it as computed
   facts in events, or as query tools (`effect: none`, auto-executed, answer in
   `command.outcome.result`). PPMA has **no domain modules**. The model may still do ordinary maths.
2. **Heavy or open-ended work is a dispatch** (ADR-0014): a bounded agent closes the loop and
   reports back a proposal.
3. **The cross-app playbook is memory.** It consists of beliefs about how plugged-in apps relate
   and when to poke which tool. It is learnable: never pinned, carries provenance, and morphs with
   outcomes. It starts in one of two ways:
   - a suite may ship a **guide** (data, not code) that seeds the playbook; a suite is expected
     to ship one, and PPMA warns if it is missing;
   - otherwise PPMA writes the playbook itself by scanning the manifests.

   The unit PPMA connects is always the app. Any app not covered by a guide, including one
   plugged in later, gets the manifest scan. There is no plugin API.
4. **Raw is preserved by reference.** PPMA sees only what apps emit; it never captures ambient
   activity. Each app defines its event construct in its manifest: past-tense facts, its domain
   computation, and references (`{app}://` resources) to raw artifacts worth remembering. The app
   keeps them resolvable via `resources.read`.
5. **PPMA can perceive raw artifacts** lazily through the `perceive` port, for its own purposes:
   cross-domain relevance, re-interpretation, explanation, checking an app's claim, and input no
   app owns. The app stays authoritative for its domain quantities. A conflicting reading becomes
   a low-confidence belief or a question, never an override. PPMA stores references, captions and
   embeddings, not copies.
6. **Missing evidence is recorded.** When PPMA wants raw an app never emitted, it records the miss
   (app, event type, what was wanted) instead of failing silently. That is feedback for improving
   the app, not a core change.

## Consequences
- Confidence comes from evidence in memory (pattern support, outcome history), not from a guide.
  Cold start means more asking; it falls as outcomes accumulate.
- Contract v0 needs no change: events, query tools, resources and `resources.read` exist.
- How a guide reaches PPMA is open: the demo loads it from config; long term it is probably a
  contract route next to manifest registration.
- No domain-specific code enters `src/ppma/`. Suites own their domain quality.
