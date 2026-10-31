- 2026-10-31 — **Refused claims and independent mission retries can progress (#2165)**:
  A fresh owner handover, or a renewed offer from the app, reopens a claim the app refused
  without granting ownership; the reported cause is retained, and a later outcome that names no
  cause cannot erase it. An outcome the app never reported stays unsettled rather than lost
  (ADR-0039 Amendment 2, #2109), so a failed handler is not treated as a refusal. Only `about`
  links select a Worker without an exact work key, so a document retry cannot inherit an
  unrelated task through a contradiction or evidence link. Queued mission notifications say
  execution has not started and name the prior dispatch: the Core composes their wording from
  the committed queue state, rewriting only the dispatch's own bound companion, never the
  model's goal after the clearance and health checks have read it. A lost claim is not re-claimed
  by a model proposal either: only the Core's own path on a fresh owner handover claims it again.
  Unknown executions remain fenced; this does not assert that a model timeout
  or provider outage has been repaired.
