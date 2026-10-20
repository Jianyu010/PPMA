- 2026-10-20 — **The dispatch roster refreshes when an engine changes (#934)**: the settings page
  re-reads the roster on `ppma:engines-changed` (and after a rejected check-in), so a slot that
  stops being an openai engine loses its "API engine" checkbox instead of sending an id the
  backend rejects. The API engine stays a real, checkable dispatch agent, as #855 intended.
