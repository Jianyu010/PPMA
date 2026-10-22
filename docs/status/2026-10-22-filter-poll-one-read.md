- 2026-10-22 — **Configure app's filter poll keeps one read in flight (#1167)**: *What PPMA
  holds back* skips its 3 s poll while its last `GET /_local/filters` is still pending, so a slow
  route no longer stacks reads. A lift's own read still starts at once and is the one shown; once
  it answers, polls resume even if an older read never does.
