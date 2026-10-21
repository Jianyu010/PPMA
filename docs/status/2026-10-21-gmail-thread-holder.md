- 2026-10-21 — **Gmail reports `app.holder` per mail thread so mail Workers retire (#1007)**: the
  connector keys a thread as `gmail://thread/<threadId>` (the same URI its message events now
  carry) and reports it once when its state changes — open as `holder: none`, `closed: true` when
  the thread is archived (INBOX gone from every message) or trashed, while a reply, a read or
  silence never closes it. The history sync now requests `labelAdded`, `labelRemoved` and
  `messageDeleted` beside `messageAdded`, and a small per-thread memory keeps repeat syncs silent.
