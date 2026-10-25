- 2026-10-25 — **The log says why a full-surface ask restarted (#1380)**: each Codex Core ask
  logs `codex session … start=resume|fresh reason=…` (`none`, `busy`, `idle`, `max_turns`,
  `growth`, `delta`, `too_large`, `compacted`), and each stable-layout render logs `surface
  layout render … reason=…` (`appended`, or the rebase cause `first`, `idle`, `left`,
  `settled`, `costly`, `long_log`). Names and sizes only; no behaviour changes. Part of #677.
