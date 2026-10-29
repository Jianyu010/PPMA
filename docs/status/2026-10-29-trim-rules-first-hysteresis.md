- 2026-10-29 — **A trim lets the rules shrink the surface first and aims well below its trigger
  (#1279)**: the trimming pass retires what has run its course before any model ask and asks
  nothing when that alone brings the surface under the trigger; every ask is told the aim (half
  the trigger), the next trigger is twice what a pass left (was +25%), and a complete pass that
  could not reach its aim records a retry time, so a surface neither the rules nor the model can
  shrink is no longer trimmed minute after minute.
