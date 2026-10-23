- 2026-10-23 — **A sliced exit check renders the whole surface once (#1228)**: `exit_check`
  measured the whole external surface with `exit_slice.fits` and then `select` measured it
  again at its top, so every sliced check paid the surface twice; the check now picks the
  neighbourhood through `exit_slice.slice_neighbours`, which assumes the surface does not fit
  (`core/commander/exit_slice.py`).
