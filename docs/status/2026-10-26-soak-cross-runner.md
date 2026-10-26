- 2026-10-26 — **The soak compares with the previous report on any runner (#563)**: the nightly
  soak reads the newest unexpired synthetic report artifact from `main` that matches its agent and
  model, copies it into the runner's `SOAK_DIR`, and then compares as before. This makes last
  night's baseline visible whichever `ppma-gate` runner wrote it, without a shared directory or a
  pinned runner. The read is soft and read-only: a missing token, artifact, or unreadable report
  leaves only this runner's local reports and never fails the night. Offline tests cover newest
  match selection, stale/wrong-model/expired artifacts, malformed archives, path-shaped member
  names, and local-write preservation; real cross-runner comparison still needs a live nightly.
  No release gate or tag rule changed.
