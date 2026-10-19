- 2026-10-19 — **The Commander's plans reach Work at hand (#781)**: the owner-only `GET
  /v0/spaces/{space}/plans` reads a space's plans as `PlanView`s — a human title from the
  `about` entries and next step, the due time and step count, never raw ids. The About you panel
  lists active plans next to in-flight dispatches and sends stopped/ended ones to Work done.
