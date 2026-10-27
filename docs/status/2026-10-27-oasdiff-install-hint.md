- 2026-10-27 — **The missing-oasdiff hint works again (#1340)**: `make contracts-breaking`
  without oasdiff now points to the release binaries (or `brew install oasdiff`), names no Go
  package path, and says the failure is a missing tool, not a contract break.
