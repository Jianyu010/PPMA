- 2026-10-28 — **A declined attempt records the spend it can account (#1284)**: the scenario
  README documents `{"blocked": reason}` for an entrypoint that cannot honestly run an attempt,
  and the live entrypoint returns it, but the runner had no such form: it refused the receipt as
  `incomplete or over-budget executable evidence`, dropped the reason, and every declined row
  left `observed_calls_complete` false. The Weekly proof refuses a lane whose physical spend is
  unaccounted, so one `install-clean` case BLOCKED by a failed stable-release pre-fetch — a
  known zero, it never installs or starts anything — was enough to refuse the checkpoint.
  The runner now accepts only the narrow form: one printable line of at most 200 characters and,
  optionally, a `calls_used` within the case's budget (zero on the fake row). It records
  `BLOCKED` with `entrypoint blocked: <reason>` and the stated spend, never a pass, and omits
  the count when the entrypoint leaves it out. The install entrypoint states zero for its
  pre-fetch decline; the live entrypoint states zero only for the three refusals that happen
  before the case plays and leaves an `evidence missing` decline unaccounted. Because that line
  is the only child-chosen text the report republishes, a reason matching a secret shape — or
  carrying a value the runner handed that child: an OpenAI-compatible endpoint's opaque key,
  which no shape matches, or the base URL itself, which may carry its secret in the query — is
  replaced by `reason withheld: secret-shaped text` while the spend is still recorded (review
  F1, F2).
  Everything else is still the usual malformed receipt. No observation is promoted and every
  `weekly_checkpoint`/`stable_release` field stays `NOT_AUTHORIZED`.
