# ADR-0018: The surface — exposed hubs with memory attached; attention drives proactivity

- Status: Superseded by ADR-0025 (2026-10-16); was Accepted (2026-10-11, #71)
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
   decay policy id); `band`; open command ids; `next_crossing_at`; provenance. A contested pair
   (ADR-0016 §3) attaches both items with the role `contested`; the hub cannot resolve while the
   pair stands. Command and dispatch
   records retain their originating hub ids; decision finalization writes these links atomically
   (ADR-0017 §1).
3. **The surface holds pointers and attention, never claims.** Facts live only in memory items. A
   hub's summary is re-rendered from its attached items. One source of truth.
4. **Surface maintainer** (stage 3 of ADR-0017). Compares the staged memory operations with the
   current surface and lifecycle bookkeeping and emits surface operations: `attach`, `detach`,
   `bump`, `spawn`, `merge`, `split`, `resolve`, plus updates to status and open command ids.
   Apply the final staged item state, not every intermediate operation independently:
   - An unverified `contradict` (ADR-0016 §3) always surfaces: attach both items as `contested`
     to the hub that holds the old item, or spawn one without consulting the spawn policy. Once
     the pair is settled, the superseded items detach as below.
   - `observe`, `replace`, `reinforce`, `contradict`, `promote`, `link`: attach relevant active
     items and refresh summaries; an attention increase needs new relevant evidence under policy.
     Duplicate support, promotion alone or bookkeeping alone never implies a bump.
   - Item `resolve` / `deactivate`: detach that item from active hub membership and recompute the
     summary; do not bump or spawn a hub for the departing item. Historical links remain in
     provenance. Resolve the hub if no live situation or pending work remains; another active
     item or pending command can keep it open.
   - `supersede`: replace the old pointer with the active successor where still relevant; otherwise
     detach. Recompute attention from the change and evidence, never bump simply for retiring the
     old item.
   - An active item matching no hub can spawn one if the spawn policy passes (category salience and
     confidence; links to active goals raise spawn priority but are not a required factor, so a
     routine unrelated to any goal can still surface); otherwise memory changes quietly.
   - Outcomes, expiry and dispatch completion update pending work and waiting status through their
     recorded hub links even if no memory item changes. Attention effects follow decision 8.

   Detachment, resolution and replacements still appear in the surface diff, so decide can, for
   example, cancel an obsolete plan without artificially increasing importance.
5. **Importance decays lazily.** Its value at time t is computed from (`i0`, `t0`, policy); there
   are no per-item ticks. The maintainer schedules only **threshold crossings** (band change, the
   resolve floor, a hold-until such as wake time) as `TimerTrigger`s in the Runtime scheduler.
   These internal triggers enter Runtime lanes: they are how it acts without an incoming event.
   A resolve-floor crossing may retire attention to a hub; it does not resolve or deactivate its
   attached memory items. Low attention is not evidence that a claim is false or a situation fixed.
   A memory lifecycle change requires its own evidence/TTL policy and decompose step (ADR-0017).
   Recompute crossings after a bump or policy change; discard stale timers against current hub
   state. Restart recovery must restore pending deadlines from committed state.
6. The surface is committed state (through `epistemic.commit`, with provenance), so it survives
   restarts and `explain` can cite it. In principle it can be rebuilt by replaying the ledger
   through the pipeline; that is a recovery path, not the normal one. Restart survival requires a
   durable adapter and scheduler recovery in the implementing PR; today's in-memory fake backend
   and command timers do not yet provide it.
7. **Decide acts on surface changes, not on raw events.** The decide stage reads the surface diff
   (hub spawned, band crossed, status changed, an ask expired) and returns the
   `ActivationDecision`. For event and timer triggers, no surface change ⇒ `NOOP` or
   `UPDATE_STATE` only. A `UserMessageTrigger` (converse) is the exception: it always gets an
   answer, composed from memory and the surface, even when no hub changes. (ADR-0020, proposed,
   removes this exception: chat moves to agents that use PPMA's memory.)
8. Silence (ADR-0011) feeds attention: an ignored or dismissed ask is an outcome that bumps or
   lowers its hub per policy; `no_outcome` (app silence) closes outstanding command tracking but
   does not touch importance or imply anything about the user's preferences. An outcome closes
   only its own command; a hub with other pending work must not be resolved solely for that reason.
9. Policies plug in, the shape does not: decay half-life, bump sizes, band thresholds and the spawn
   rule are policies per category of attached items, configured in `bootstrap`. Demo values
   (36 h half-life, +0.3 per new episode, +0.2 per ignored ask; bands high ≥ 0.7, medium ≥ 0.4,
   low ≥ 0.15, resolve < 0.15) are one such policy. Importance is clamped to [0, 1].
10. The surface is internal. Memory views (`about_me`, `project:{id}`) follow ADR-0016 §7: render
    relevant active memory items, including those with no hub. `ui.*` commands may present
    decisions and summaries based on hubs and their supporting items, through normal command
    calibration and app execution policy. A `surface` view on the wire is possible later; not now.
   Every command targets exactly one app (contract). Choosing which app receives it is an ordinary
   action decision, learned like any playbook knowledge (`procedure` items seeded by the suite guide
   and adjusted by outcomes), with no contract field and no designated "UI host". The mega-entrance
   shell is not connected to PPMA; it only arranges the apps' own cards. A notification centre, if a
   suite wants one, is a standalone app with a manifest that PPMA targets like any app (in the
   health suite today that is the `megaentrance` app).

## Consequences

- The Runtime needs the general scheduler the demo already plans (§8.2).
- Demo scenario 2 exercises hub spawn at 02:14, a hold-until crossing at 07:00, an ignored ask,
  decay and attention retirement. Its "all clear" comes from the health app's own clearing fact
  (`health.monitoring_completed`), not from attention decay: resolving a belief needs evidence,
  and domain conclusions remain the app's responsibility (ADR-0013).
- `explain` basis = hub → items → replicas → ledger events.
- Risk: hub spawn and merge are judgement calls (LLM or rules); wrong hubs mis-aim attention, so
  spawn and merge must be logged with their basis and be easy to correct.
