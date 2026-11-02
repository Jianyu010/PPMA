# Main convergence ledger

This records continuing PPMA development to account for when Linkie replaces main. It is an
inventory, not a claim of implemented parity. Follow the [branching and cutover procedure](../procedures/branching-and-cutover.md).

- Source baseline: `064dca110677708de19ce113b95e8ff54818c286`.
- Latest inventoried main SHA: `0a66d0dcc24fa0158c2b29ccd41f4e2d02f4adb5` (fetched 2026-11-02).
- Final convergence cutoff: **not selected**; refactor implementation has not started.
- Porting status: **not started**. No item below is verified in Linkie.

## Changes after the source baseline

First-parent changes are integration units, not a substitute for inspecting each PR's actual
behavior, associated tests and later corrections. This initial inventory records all six changes
present at the scan; refresh it as main advances.

| Main change | Source | Linkie owner / assessment | Disposition and evidence |
|---|---|---|---|
| `2406640b2` — Merge pull request #2255 from Jianyu010/fix/1284-receipt-platform-vocabulary | [Commit](https://github.com/Jianyu010/PPMA/commit/2406640b2b6e1b4b78df0531e5f5c4df46ceac63) | Pending contract/behavior assessment | Pending; no port or equivalence claim |
| `9506e07ae` — Merge pull request #2254 from Jianyu010/feat/1293-interruption-pins | [Commit](https://github.com/Jianyu010/PPMA/commit/9506e07ae2a71e6839f1dc78895cca93a2811278) | Pending contract/behavior assessment | Pending; no port or equivalence claim |
| `f58e95079` — Merge pull request #2260 from Jianyu010/fix/2095-converse-request-receipt | [Commit](https://github.com/Jianyu010/PPMA/commit/f58e95079c5e354f3dbf9518acd019f5b261a3c4) | Pending contract/behavior assessment | Pending; no port or equivalence claim |
| `215aab6da` — Merge pull request #2257 from Jianyu010/fix/1284-e2e-evidence-mirror | [Commit](https://github.com/Jianyu010/PPMA/commit/215aab6da242417e7796666e157c1010b6d1bc04) | Pending contract/behavior assessment | Pending; no port or equivalence claim |
| `844367e55` — Merge pull request #2258 from Jianyu010/ci/2096-seeded-probes | [Commit](https://github.com/Jianyu010/PPMA/commit/844367e55407a85ae9b01255a20fba3edfc4f344) | Pending contract/behavior assessment | Pending; no port or equivalence claim |
| `0a66d0dcc` — Merge pull request #2262 from Jianyu010/status-summary/nightly | [Commit](https://github.com/Jianyu010/PPMA/commit/0a66d0dcc24fa0158c2b29ccd41f4e2d02f4adb5) | Pending contract/behavior assessment | Pending; no port or equivalence claim |

## Per-change record at assessment/port time

Record the source commit/PR and relevant follow-ups, user-visible behavior or operational
guarantee, target package, contract impact, port PR/commit, regression/conformance coverage,
paired performance evidence where relevant, and reviewed final disposition. Preserve the old
source reference even if implementation is rewritten rather than cherry-picked.

A checked box or a matching function name is not parity evidence. Main's new functionality and
fixes must be preserved in Linkie's interfaces; mechanically obsolete implementation details
need a documented applicability decision. No pending item is silently omitted at final cutover.

## Refresh and final audit

Refresh through a pinned main SHA using first-parent history from the last inventoried SHA;
append new integration units and inspect their diffs. Record the new scanned SHA only after the
inventory includes every intervening unit. Fetching main never merges it into this branch.

Before replacement, reconcile the complete range from the original baseline through the final
cutoff, including changes landed during convergence. Verify all applicable developments against
the assembled Linkie candidate and latest main behavior, while preserving inherited best-verified
performance bounds. Source baseline, scanned main, final cutoff and tested Linkie SHA are distinct.
