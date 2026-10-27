- 2026-10-28 — **The Weekly's native link case runs (#1785)**: `linking-native-app/native-sender`
  is `implementation: automated` through `tests/scenarios/link_entrypoint.py::run_case`: a fresh
  PPMA (default path, strict auth, the row's engine capped at the case's `budget.calls`) links
  `tests.native_app` by `POST /_local/apps`, the App's own `<app>.note` reaches the ledger through
  the link, and the four spec §7.3 files are written. Unreadable reads or an unknown call count
  leave the attempt BLOCKED; a refused link FAILs it. Its budget is now 8 calls / 5 minutes (one
  note's intake costs 4 asks); it stays `probation`.
