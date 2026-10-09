# ADR-0018: The surface — exposed hubs with memory attached; attention drives proactivity

- Status: Proposed
- Date: 2026-10-10
- Refines: ADR-0011 (silence feeds attention)

## Context

See ADR-0016 for why memory is the kernel. This ADR builds on ADR-0016 and ADR-0017.

The vision deck (p5) calls the surface "what the user sees: calendars, notes, plans and briefs that
are always current, without being asked"; the original Chinese architecture has "Surface Delivery".
The experiment's exposed face (a representative exposed, replicas attached) is the same idea one
level down. The demo needs importance, decay, bands, holding a notification until wake time, and
resolution (demo plan §7). An earlier discussion proposed making the surface fully derived; it is
stored instead (decision 6) because hub formation is a judgement that cannot be cheaply recomputed.

## Decision

1. The surface is a small set of **hubs**. A hub is a live situation or thread ("this week is
   drifting from the weight goal", "watching an unusual heart rhythm", "Saturday tennis being
   arranged"). Memory items attach to hubs (many-to-many). A hub exposes a summary and a status; the
   attached items stay underneath. Same two-level idea one level up: replica → item → hub.
2. Hub shape (kernel, fixed): `hub_id`; `summary` (rendered); `status` (`open` | `watching` |
   `waiting_on_user` | `resolved`); attached items with a role; importance state (`i0`, `t0`,
   decay policy id); `band`; open command ids; `next_crossing_at`; provenance.
3. **The surface holds pointers and attention, never claims.** Facts live only in memory items. A
   hub's summary is re-rendered from its attached items. One source of truth.
4. **Surface maintainer** (stage 3 of ADR-0017). Compares the staged memory operations with the
   current surface and emits surface operations: `attach`, `detach`, `bump`, `spawn`, `merge`,
   `split`, `resolve`. Rules: an operation on an item already attached to a hub → attach and bump
   that hub; an operation matching no hub that passes the spawn rule (policy: category salience ×
   confidence × links to pinned goals) → spawn a hub; otherwise no surface change: memory changed
   quietly. Most events end here.
5. **Importance decays lazily.** Its value at time t is computed from (`i0`, `t0`, policy); there
   are no per-item ticks. The maintainer schedules only **threshold crossings** (band change, the
   resolve floor, a hold-until such as wake time) as `TimerTrigger`s in the Runtime scheduler.
   These timers are PPMA's own doorbell: they are how it acts without an incoming event.
6. The surface is committed state (through `epistemic.commit`, with provenance), so it survives
   restarts and `explain` can cite it. In principle it can be rebuilt by replaying the ledger
   through the pipeline; that is a recovery path, not the normal one.
7. **Decide acts on surface changes, not on raw events.** The decide stage reads the surface diff
   (hub spawned, band crossed, status changed, an ask expired) and returns the
   `ActivationDecision`. For event and timer triggers, no surface change ⇒ `NOOP` or
   `UPDATE_STATE` only. A `UserMessageTrigger` (converse) is the exception: it always gets an
   answer, composed from memory and the surface, even when no hub changes.
8. Silence (ADR-0011) feeds attention: an ignored or dismissed ask is an outcome that bumps or
   lowers its hub per policy; `no_outcome` (app silence) does not touch importance.
9. Policies plug in, the shape does not: decay half-life, bump sizes, band thresholds and the spawn
   rule are policies per category of attached items, configured in `bootstrap`. Demo values
   (36 h half-life, +0.3 per new episode, +0.2 per ignored ask; bands high ≥ 0.7, medium ≥ 0.4,
   low ≥ 0.15, resolve < 0.15) are one such policy.
10. The surface is internal. Memory views (`about_me`, `project:{id}`) and `ui.*` commands are
    renderings of it for apps. A `surface` view on the wire is possible later; not now.

## Consequences

- The Runtime needs the general scheduler the demo already plans (§8.2).
- Demo scenario 2 maps one to one (hub spawned at 02:14, held until 07:00 by a hold-until crossing,
  bumped by the ignored ask, decays, resolves under the floor and leaves the active view while the
  ledger keeps it).
- `explain` basis = hub → items → replicas → ledger events.
- Risk: hub spawn and merge are judgement calls (LLM or rules); wrong hubs mis-aim attention, so
  spawn and merge must be logged with their basis and be easy to correct.
