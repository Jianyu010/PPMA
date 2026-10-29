- 2026-10-25 — **An unreadable volume is not reported as a full one (#773)**: §8.5 line 206 asks
  for the free space on the installed volume, and `_free_disk` answers `0` when `disk_usage`
  refuses — a volume that is not mounted, or one a sandbox denies. `fits()` reads that `0` as
  "nothing fits", which is the right refusal, because nothing is promised to fit a volume nobody
  read; but both sentences that carried it to the owner said the disk was full, sending them to
  look for room that may be there in plenty. `_may_offer`'s own docstring already held the rule
  these two sentences broke: an unreadable reading is never spent as a refusal. The sentinel now
  has its own sentence at each place the number reaches the owner — the candidate list says this
  system does not report the free space, and the install refusal says this build could not read
  the volume and so cannot say whether the download fits, instead of "0.0 GB is free, so free some
  space". Nothing is offered either way and no candidate starts fitting: only the reason changes,
  from a fact that is false to the one that is true. A volume read and merely short (one byte
  free) keeps the old sentence, and is tested to keep it, so the new branch cannot swallow the
  case it was carved out of.
