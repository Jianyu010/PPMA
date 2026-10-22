- 2026-10-22 — **The `code` connector reports a round of activity once (#1147, part of #677)**:
  after its history import, each GitHub issue or pull request and each local worktree holds its
  changes until it has been quiet for 15 minutes (an hour at most) and goes out as one event:
  superseded updates, check results, same-reviewer reviews and branch switches are dropped, new
  comments merge into one `commented`, and the rest ride in an additive `also` list under the
  most telling change's type. Opened, merged, closed, reopened, assignments and review requests
  go out at once. Replayed over the owner's 2026-10-22 ledger (`python -m ppma_code.replay`):
  831 `code.*` events become 282 reports, about 2,180 Core asks become about 740, nothing urgent
  dropped.
