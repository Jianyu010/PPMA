- 2026-10-27 — **Removal-marker accounting counts each dead line once (#1393)**: a departed
  entry's line that lives in the changes log is no longer counted again as dead (only its old base
  line is), so the stable layout rebases when re-sending really has cost one rebase; and an
  unsliced `ingest.trim` renders its surface before stamping its labels, so after an idle rebase
  it is no longer stamped with the labels of a departed line it no longer carries.
