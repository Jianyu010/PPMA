- 2026-10-27 — **The Commander's decide ask reads a slice, not the whole surface (#1244)**:
  `command.decide` used to carry the whole external surface on every wake — ~244k estimated
  tokens (381k at the peak) on the owner's install, ~100 wakes an hour, half of all uncached input,
  and past the model's 272k default window, so every decide paid the long-context rate. It now
  carries the part of the surface closest to what woke it, under `DECIDE_SLICE_TOKENS` (32k,
  `core/commander/decide_slice.py`), picked with no model by the ranking the gate and the creating
  stages already share (`core/ingestor/closeness.py`): the entries the wake names and the entries
  they link to, one hop, then the entries PPMA has work open on (commands, dispatches, plans) and
  the entries that hold work (ADR-0039), packed first and uncapped; the durable `profile` tier
  next, within half the part at most; then the entries closest to the wake — its ids, its text,
  the apps its events came in, and the situations expiring within a day. A surface within the
  budget is still read whole, through the stable layout where the Core has one (#677), so a small
  space, a replay cassette and every existing test ask exactly what they asked before. A sliced
  ask renders plain (a view that differs per wake has no base to cache), says it sees a part, and
  is retried once from the permitted entries under the same budget (#447).
