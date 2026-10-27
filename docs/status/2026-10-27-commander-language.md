- 2026-10-27 — **What the Commander writes follows the conversation's language (#1024)**: the
  follow-up #931's acceptance criteria asked for. The converse reply already followed its turn,
  but the `ui.notify` body, the `ui.ask` question and options, and the brief the Commander writes
  on a wake were asked for without a language policy, so they came out in whatever language the
  model defaulted to — English, whatever the user wrote. `command.decide` now carries the same
  `core.reply_language` policy, worded for a decision (`copy_instruction`): the waking request's
  own turn when the wake has one, else the conversation's last clear turn, else English — read
  once through `facade.turns`, the same bounded ledger read the reply's fallback makes, so the two
  paths never disagree. The bullet names every text the user reads (a notify's title and body, an
  ask's question and options, a brief's title, `body_markdown` and resource titles) and keeps
  everything that is not text the user reads — the JSON property names, tool names, ids, times and
  the other structured values — exactly as the request writes them. The boundary is drawn by what
  the user reads and never by the argument: a `ui.notify`'s body *is* a command argument and is
  translated (review F2). The turn is read off the wake's own events alone: a command issued on a
  Chinese request keeps that request among its `event_ids` while it is open, and reading the turn
  off that provenance answered in Chinese again when the answer to old work arrived after the
  conversation had moved to English (review F1).
  An English conversation adds no bullet — the framing is English already, and the ask keeps its
  cacheable prefix — unless the user explicitly asked for English. The exit check's verdict is the
  Core's own word, not a `ui.*` text, so it is unchanged.
