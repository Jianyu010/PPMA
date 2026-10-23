- 2026-10-24 — **A shadow sample of zero now says why (#773 §18, H03, H05)**: the store counted
  what happened to pairs it held, so a request that was never offered left no trace at all
  and "no pairs answered" could not be told apart from "nothing was ever drawn". The store
  now counts a skip with a short reason — `switched-off`, `no-local`, `not-drawn`,
  `other-task`, `unnamed` — and `GET /_local/routing/diagnostics` carries a `shadow` block
  with `stored`, `held`, `pending`, `settled`, `answered`, `failed`, `duplicates`,
  `busy_skips`, `dropped`, `closed_skips` and those reasons. Two rules fell out of it: the
  shadow is its own switch, so a request the router delegates straight to the API is still
  offered (the dial being off is not the owner withdrawing the measurement), and the delegated
  path now counts `no-local` instead of returning before the shadow sees anything. The block
  is integers and words, never a request id, label, prompt or answer.
