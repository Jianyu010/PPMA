- 2026-10-29 — **A trim lets the rules shrink the surface first and aims well below its trigger
  (#1279)**: the trimming pass retires what has run its course before any model ask and asks
  nothing when that alone brings the surface under the trigger; every ask is told the size it
  actually carries (measured again after the rules) and the aim (half the trigger); a pass that
  reached its aim leaves the next trigger twice what it left, one that missed it leaves the
  trigger it ran at — the trigger can fall but never rise past the one a trim passed. A pass that
  asked the model and missed its aim records a retry time, so a surface neither the rules nor the
  model can shrink is not trimmed minute after minute; a rules-only pass records none, so the
  cheap rules are never throttled by their own success.
