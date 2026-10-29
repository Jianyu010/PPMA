- 2026-10-29 — **A failure carried out of the router says whether its spend is a
  bound (#2073)**: when every leg failed, `local_router` handed the accumulated spend to the last
  error without marking it. An earlier leg that reported usage and a later leg that reported none
  therefore left the caller a total with `cost_known=True` — spend the router never observed,
  presented as a complete measurement. That path now goes through the same `with_unmeasured` the
  successful reply already used, so a total that leaves a leg out is a lower bound rather than a
  measurement, and a failure that saw nothing anywhere still reports `usage = None`.
