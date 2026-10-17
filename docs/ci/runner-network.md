# PPMA self-hosted CI: slow checkout diagnosis

## Root cause observed (2026-10-17)

The `PR hygiene` job on PR #492 (Actions run 39030308783, job 117389264063)
spent almost five minutes in `actions/checkout@v7`: two HTTPS fetches to
`github.com:443` failed after 134,860 ms and 132,432 ms before the job was
cancelled. Neither `scripts/ci_hygiene.py` nor Gitleaks executed. `CI/check`
also retried twice but eventually fetched and ran the full test suite.
This is evidence of intermittent self-hosted runner **egress connectivity**,
not slow PR rule evaluation.

## Immediate diagnosis and safe behavior

The self-hosted `CI/check` and `PR hygiene/hygiene` jobs now make **one**
TLS-verified, advisory HTTPS probe before checkout (3-second connect,
6-second total timeout). If it fails, the workflow emits a diagnostic
warning but lets the real `actions/checkout` continue. A transient
connectivity outage, alternate Git proxy or retry can still permit success.
Only the actual checkout and subsequent mandatory checks decide success:
a failed checkout always fails the required job; no failing or skipped
test/scan is ever treated as green. This avoids making temporary outages
*more* expensive by spuriously failing otherwise successful jobs.
It does not shorten an actual `git fetch` network timeout. Repair the
self-hosted Runner's network route to eliminate that latency.

All checkout history remains complete (`fetch-depth: 0`), because Contract
Breaking and Gitleaks inspect tags and the PR history. No required check
or native GitHub token permission is relaxed.

To reduce unnecessary Gate checkouts, the merger wakes for successful
PR-related tier-1 completions **and every PR-related OpenCode Review
completion** (including a non-success review run, because `auto` can
re-evaluate a previously valid review then). It also wakes for existing
maintainer approval, manual dispatch and the 15-minute sweep. The merger
checks the actual `merge-gate` status before any merge. Failed/cancelled
tier-1 runs still use **revoke**; they cannot promote a red check to green.

The Hygiene Gitleaks step now explicitly requires the current checkout
to have succeeded. Failed checkout must not scan a stale self-hosted
workspace or report a misleading successful secret scan.

## Runner-host remediation (requires SSH/admin access)

Run these commands on the **self-hosted runner** (not inside an untrusted PR):

```bash
curl -4 -IL --connect-timeout 5 --max-time 10 https://github.com/
curl -IL --connect-timeout 5 --max-time 10 https://api.github.com/
timeout 15 git ls-remote https://github.com/actions/checkout.git HEAD
getent ahosts github.com
env | grep -iE '^(http|https|no)_proxy='
```

Compare IPv4/IPv6 and proxy routes. Check DNS and outbound firewall rules
for `github.com:443` separately from `api.github.com`; one may work while
the other stalls. Keep TLS certificate verification enabled. Fix network
reachability at the Runner host to **reduce successful-job duration**;
preflight alone only shortens failure diagnosis.

## Merge safety

A passing `check`/`hygiene` alone does not authorize merge. This change
modifies CI-sensitive workflows, so it must receive a human maintainer
`ready` and a green `merge-gate` on the current head. Missing
branch protection (tracked in #491) is a separate owner/admin problem and
must not be bypassed to improve perceived throughput.
