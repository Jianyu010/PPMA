- 2026-10-19 — **A proactivity dial (#820)**: Settings → *Proactivity* sets how readily PPMA
  acts on its own, in five levels (Off, Quiet, Balanced = today's behavior and the default,
  Active, Eager; `core/proactivity.py`, `/_local/proactivity`). A level sets which wake kinds
  reach `command.decide` (the rest are held with no model call and counted), one framing line,
  and the most asks in a row; at Off a plan's effect step is held. A user request is answered
  at every level. Auto-execute vs ask stays the app's (ADR-0006); moving it waits for #821.
