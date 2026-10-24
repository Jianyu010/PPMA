- 2026-10-24 — **The dial now only reroutes the interactive reply (#773 §20 I04)**: the router
  used to route and slice every ask that reached it, including a `mission.run`, so with local-first
  a dispatch could be handed to the local model — which has no tools — and every ask was given the
  fifteen-second interactive slice whatever budget it was opened with. Handoff §12 opens by scoping
  the switch algorithm to asks with no external tool effects, §17.5 hands `mission.run` back to the
  existing mission delegate with its own trust and bounds (the local model must never silently
  become a mission executor, and a mission that already ran on an engine must never be run again
  somewhere else), and §12 point 1 bounds the *interactive* entry at 30 seconds. A task that is not
  the interactive reply is therefore delegated to the chain below untouched, its own deadline and
  budget travelling with it, and the only thing recorded is the `other-task` skip. A reply the
  runtime stamps `<task>@<media>` is the same interactive reply and is still dialled; the picture is
  weighed by the existing window and media checks instead. As a quality decision the scope is the
  same: a command decision or a dispatch has its own contract, so it cannot be re-run for a
  comparison until something knows what "correct" means for it (D4, H04).
