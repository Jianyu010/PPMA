- 2026-10-21 — **The reply's language follows the user's turn (#931)**: A converse reply (the
  request box's answer included) is now asked for in the language of the turn itself: an
  explicit request (`请用英文回答`, `Please respond in Chinese`) wins, else the turn's own
  language (Han characters carry the sentence; code, URLs and numbers show none, and such a
  turn falls back to the conversation's last clear turn in the space's newest ledger window,
  then English), with Traditional detected from Traditional-only characters and "Chinese"
  without a script inheriting the turn's. The framing carries one instruction to write the
  whole reply in that language whatever the rest of the request is written in, never
  translating identifiers, code or quoted text. The Commander's `ui.*` commands are tracked
  separately.
