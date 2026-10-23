- 2026-10-23 — **A send is settled against the row as it exists, not as it was read (#1328)**:
  Delivering a send ends by committing its outcome, and that commit raced both a concurrent
  widening and a concurrent delivery pass. The settle now re-reads its row under the per-task lock
  and commits with the version it read (``expected_version``), so losing that race retries instead
  of writing a stale snapshot back over a body, route set, or reference list another writer had
  just replaced. A row a concurrent attempt already moved to a settled state is reported as that
  outcome rather than re-sent, and a row that was re-authorized while it was being delivered is
  reported for a retry rather than overwritten, because the authorization it was sent under is no
  longer the one the row names. Delivery also renders from the row it re-reads, so the bytes belong
  to the authorization that admitted them. Routes carry an ``expires_at``, and egress now honours
  it: an expired route is not delivering, so a send naming only expired routes is refused
  terminally instead of delivered under an authorization that has lapsed, while a send naming
  several routes still goes as long as one of them is alive. The clock the gate reads is injected,
  so the check is made against the same clock the delivery ladder uses and can be driven in a test.
  When every attempt to commit the outcome loses that race, the sender still stamps the row with
  ``sent_at``, because a row that may have left must never be re-widenable; that stamp now carries
  the data-quota charge the attempt computed on its way to the inbox, so a delivery whose receipt
  was lost is not also a delivery the budget never saw.
