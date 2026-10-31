- 2026-10-31 — **Failed claims and independent mission retries can progress (#2165)**:
  A fresh owner handover reopens a failed claim without granting ownership; the reported cause
  is retained. Only `about` links select a Worker without an exact work key, so a document retry
  cannot inherit an unrelated task through a contradiction or evidence link. Queued mission
  notifications say execution has not started and name the prior dispatch: the Core composes
  their wording from the committed queue state, rewriting only the dispatch's own bound
  companion, never the model's goal after the clearance and health checks have read it. A lost
  claim is not re-claimed by a model proposal either: only the Core's own path on a fresh owner
  handover claims it again. Unknown executions remain fenced; this does not assert that a model timeout
  or provider outage has been repaired.
