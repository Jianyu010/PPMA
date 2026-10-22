- 2026-10-22 — **An exit check reads the entry's neighbourhood, not the whole surface (#1169,
  part of #677)**: `command.exit_check` carries the external entries closest to the expiring one
  (its links either way, its open or held work's other entries, the same app's entries, shared
  words) within `EXIT_SLICE_TOKENS` (6k), instead of the 150–226k-token surface; a surface that
  fits goes whole, and rule 13 labels only what is shown (`core/commander/exit_slice.py`).
