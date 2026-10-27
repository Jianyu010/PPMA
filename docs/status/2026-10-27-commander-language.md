- 2026-10-27 — **What the Commander writes follows the conversation's language (#1024)**: the
  follow-up #931's acceptance criteria asked for. The converse reply already followed its turn,
  but the `ui.notify` body, the `ui.ask` question and options, and the brief the Commander writes
  on a wake were asked for without a language policy, so they came out in whatever language the
  model defaulted to — English, whatever the user wrote. `command.decide` now carries the same
  `core.reply_language` policy, worded for a decision (`copy_instruction`): the waking request's
  own turn when the wake has one, else the conversation's last clear turn, else English — read
  once through `facade.turns`, the same bounded ledger read the reply's fallback makes, so the two
  paths never disagree. The bullet names every text the user reads (a notify's title and body, an
  ask's question and options, a brief's title, `body_markdown` and resource titles) and keeps the
  JSON property names, tool names, ids and command arguments exactly as the request writes them.
  An English conversation adds no bullet — the framing is English already, and the ask keeps its
  cacheable prefix — unless the user explicitly asked for English. The exit check's verdict is the
  Core's own word, not a `ui.*` text, so it is unchanged.
