- 2026-10-22 — **The owner sees and stops intake filters in *Configure app* (#1149)**: Settings →
  *Link your apps* is now *Configure app*. Under the app tiles it lists what PPMA holds back, each
  filter under its app (and an app's details list its own): in plain words, its exceptions,
  reason, *Set by you* or *Learned by PPMA*, when, and how many events it held; stopped ones
  collapsed. *Stop filtering* calls `POST /_local/filters/{id}/lift` `{reread}` (0–50), which the
  Core commits as one decision with no model call; `explain` names the owner's action, and the
  held events chosen are read again like a Commander lift's. ADR-0042 Amendment 2 is Proposed
  (awaiting owner).
