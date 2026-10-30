- 2026-10-30 — **The Weekly's install pre-fetch asks curl whether it knows
  `--retry-all-errors` before using it, and its artifact no longer carries the raw soak report
  (#2029)**: the flag that retries a dropped TLS stream (#1922) exists only from curl 7.71, and an
  older binary refuses the option while parsing — before any transfer — so on such a runner all
  three install-feeding fetches (the API tree, Electron's `SHASUMS256.txt` and the mirror zip)
  failed instantly and the install case was `BLOCKED` every week, the exact failure the flag was
  added to prevent. They now follow `scripts/install.sh`'s own probe (`curl --retry-all-errors
  --version`, which parses the options and exits without a transfer) and pass `$RETRY_ALL`, empty
  when the local curl is too old; the run log says which of the two it got, and the missions-weekly
  candidate fetch uses the same probe. The step named "no raw model transcripts" also used to upload
  `weekly-soak/*.json` untouched, so a failing check's `details` could carry seeded request or model
  text into a 30-day artifact; a step before the upload now writes a bounded copy — every number and
  verdict kept, every string flattened and capped, containers capped — and only that copy is
  published, so the guarantee the step advertises holds.
