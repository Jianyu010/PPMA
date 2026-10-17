# PPMA home Feed: delivered-notification projection

The PPMA GUI Feed's `/_local/feed` and `/_local/feed/events` routes
are protected by loopback and owner authorization. They render **only**
durably recorded `ui.notify` / `ui.deliver_brief` commands targeting
`megaentrance`, with a matching executed `command.outcome`. A command
merely being issued, one that failed, and a Diet upload without a PPMA
notification **never** become "delivered" UI messages. The UI HTML,
layout and feed.js remain unchanged. `/_local/feed/{id}/why` uses
the existing decision explanation.

The Core still chooses whether to notify. The Health Suite guide
(`guide/bridge-user-demo.md`) says to acknowledge `diet.meal_logged`
once. Seed it with `--suite-guide` or `PPMA_SUITE_GUIDE`; both are
now honored by bootstrap. For a real test, confirm the Diet upload
returned 201, Diet's outbox delivered to the same `me` space, PPMA
issued `ui.notify`, Megaentrance sent a successful outcome, and the
item appears on PPMA's Feed.

Use `/_local/status`, `/_local/ledger`, `/_local/feed`, and the
Megaentrance `/api/feed` to distinguish "no command decided" from
"command sent but not delivered". This change covers notifications
and briefs; an interactive `ui.ask` inbox remains part of #286.
