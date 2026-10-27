# Nightly real-model performance regression monitor

The real-model `make soak` in `.github/workflows/nightly.yml` now emits a
privacy-minimized performance assessment and automatically opens or updates an
alert issue scoped to the agent/model and test-call configuration. The assessment is
**advisory**: ADR-0021 Amendment 16 leaves performance thresholds undecided and
report-only until #1287 supplies comparable baselines, so a regression warns, files or
updates its issue, and blocks neither the Nightly nor a release candidate. Turning it
into a block is a later owner-approved change. Regular PR `make check` remains
zero-model-call and unchanged.

The metrics are produced by the **actual model path**, not fake/replay calls:

| Metric | Source | Regression rule |
| --- | --- | --- |
| `model_latency_p95_s` | 95th-percentile physical ask completion `wall_s` | Current > max(1.5× baseline, baseline + 5 s) |
| `tokens_per_ask` | Input + output tokens divided by completed live asks | Current > max(1.35× baseline, baseline + 500 tokens) |
| `failed_ask_rate` | Asks that never answered after retries / attempted asks (a transient failure a retry recovered counts as `retries`, not here) | Current > baseline + 2 percentage points |

The baseline is the **median of three prior passing Nightly recordings** with
the same agent, model, `max_calls`, and request timeout, from distinct UTC
dates within the last 30 days. The prior reports are restored from workflow
artifacts by `scripts/ci_soak_previous.py`, so crossing runner hosts does not
reset the baseline. Legacy reports can supply token and failure ratios, but
not an invented P95; three nights of real latency samples are required to
activate the latency gate. Before that, the summary says `INCOMPLETE`, not
`PASS`; it never closes a prior alert. No dollar amount is claimed: pricing
data is not independently attested; normalized tokens are a cost *proxy*.

The result is a bounded `soak-perf.json` artifact plus the run's Job Summary.
On regression, the workflow warns and writes an issue with SHA/run evidence and threshold
values; another run comments once, and a fully comparable recovery of the **same
model/configuration** closes it. Changing models never clears a previous alert.
The independent missing-Nightly watchdog still detects entirely absent runs.

The browser-control GUI observation is separate and runs on the CN tier-1
self-hosted pool: the pinned Playwright Chromium has no `ubuntu26.04-x64`
download for the hp-laptop host, and hosted minutes are billing-blocked
(#342). It is still a **fake-model browser observation**, not real-model
UI/Electron acceptance, and cannot prove a release candidate on its own.
