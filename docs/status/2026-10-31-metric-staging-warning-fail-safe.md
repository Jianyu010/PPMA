- 2026-10-31 — **Authenticated metric report cleanup stays non-fatal (#1287)**: a closed or
  broken stderr cannot mask a successfully published report or an original destination collision;
  a transient staging unlink failure gets a bounded 50 ms delay before retry. Offline fault
  injection covers both publication outcomes and warning-stream failures. Performance remains
  advisory; no physical benchmark or release gate is claimed.
