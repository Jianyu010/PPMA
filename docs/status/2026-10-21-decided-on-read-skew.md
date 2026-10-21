- 2026-10-21 — **A request's feed item is done only once its Commander ask has run (#1040)**:
  `Views.decided_on` read the wake records before the event's node, so a poll whose reads
  straddled the intake commit saw the node with no wake yet and called the request done before the
  Commander was asked; the nodes are read first now. Each event of a batch intake also waits for
  the wake (its `events`), not only the batch's first.
