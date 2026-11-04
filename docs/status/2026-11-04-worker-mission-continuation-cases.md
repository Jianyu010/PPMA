- 2026-11-04 — **worker and mission-to-PR continuation scenario rows exist (#2051)**:
  the new `workers-lifecycle` scenario (weekly, fake) gives Worker routing three assembled
  rows — same work rebinds to its reviewed Worker checkpoint with the transcript preserved
  (`reviewed-checkpoint-continuation`), a different work identity routes to a fresh Worker and
  leaves the checkpoint untouched (`different-work-routes-fresh`), and blocked, failed,
  cross-space, held or forged `requires_commits` prerequisites stay RECORDED with no wake while
  an all-satisfied request becomes READY and earns its (`dependency-gates-refuse-authorization`).
  `missions-lifecycle-control` gains three weekly rows: a Feed-confirmed publication delivers
  exactly once with the previewed patch, names the one withheld draft, activates it exactly once
  through `/_local/deliveries/{id}/promote`, and survives restart rediscovery without a second
  PR (`publication-draft-exactly-once`); a ready-for-review/CI repair binds the recorded PR at
  its current head, refuses foreign heads/repos/branches/remotes/URLs before any push, and
  repeats idempotently (`ci-repair-binds-current-head`); and watch control refuses stale owner,
  epoch and revision authority and retired owners before planning anything
  (`watch-authority-fencing`). The nightly fake budget is untouched (all six rows are weekly,
  zero-model); the real-engine delegation/review rows stay the live-labelled coverage of the
  deterministic-Commander-plus-real-engine acceptance line.
