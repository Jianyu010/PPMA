# PPMA self-hosted CI: slow checkout diagnosis

## Root cause observed (2026-10-17)

The `PR hygiene` job on PR #492 (Actions run 39030308783, job 117389264063)
spent almost five minutes in `actions/checkout@v7`: two HTTPS fetches to
`github.com:443` failed after 134,860 ms and 132,432 ms before the job was
cancelled. Neither `scripts/ci_hygiene.py` nor Gitleaks executed. `CI/check`
also retried twice but eventually fetched and ran the full test suite.
This is evidence of intermittent self-hosted runner **egress connectivity**,
not slow PR rule evaluation.

## Immediate mitigation

The self-hosted `CI/check` and `PR hygiene/hygiene` jobs now attempt three
TLS-verified HTTPS probes before checkout. Every attempt has a 5-second
connection limit and an 8-second total limit; retries sleep for 2 seconds.
If all fail, the job fails visibly in roughly 30 seconds, rather than
waiting several minutes before starting useful work. The preflight must
**never** be marked `continue-on-error`. If the probe passes but a later
Git fetch still fails, the required check still fails closed.

All checkout history remains complete (`fetch-depth: 0`), because Contract
Breaking and Gitleaks inspect tags and the PR history. No required check
or native GitHub token permission is relaxed.

To reduce unnecessary Gate checkouts, the merger wakes for successful PR
tier-1 or pull-request-target review completions, along with existing
maintainer approval, manual dispatch and 15-minute sweep triggers.
Failed/cancelled tier-1 runs still go through the existing **revoke**
path, so they cannot promote a red check to green.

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
