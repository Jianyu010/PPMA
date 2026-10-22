- 2026-10-22 — **A user's filter whose exceptions together keep its whole match is refused
  (#1138)**: for an `app:*` match, the app's declared event types are checked; when every one is
  held by some exception the install is unmet with that reason, instead of a stored filter that
  holds nothing.
