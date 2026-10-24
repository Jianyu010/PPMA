# PPMA #1284 — report-only cadence evidence prototype

This package contains `scripts/ci_cadence.py` and `tests/ci/test_ci_cadence.py`. It is a standalone
**offline foundation**, **not** a PR or installed release workflow. It has no
network/model calls, GitHub token use, tag writes, or release authorization.

## Run

```sh
python3 -m pytest -q tests/ci/test_ci_cadence.py
python3 -m py_compile scripts/ci_cadence.py tests/ci/test_ci_cadence.py
```

As of 2026-10-24, all **36** isolated negative/positive tests pass. This is
not `make check`: the private PPMA repository could not be authenticated for
a full local checkout in this environment.

## Pure decisions

| API | Job | External authorization still needed |
| --- | --- | --- |
| `nightly`, `newest_nightly` | Decide if one exact main SHA has complete `check`/`soak`/`live` evidence, latest attempt wins | Trusted Actions receipt collector, main ancestry, actual `ci_nightly_tag.py` |
| `weekly` | Propose `weekly/YYYY-MM-DD` on a proven Nightly SHA, only after full automated evidence and artifact hashes | Approved scenario runner (#1285), full retained artifacts, live budget, scheduling |
| `immutable_ref` | Plan create-if-absent or identical-ref no-op; reject tag conflict | Server-side atomic GitHub ref creation and collision re-read |
| `freeze_candidate` | Freeze SHA and all 6 input digests before cutoff | Explicit #1283 decision; immutable on-server manifest and cutoff schedule |
| `release_evidence` | Refuse stale, partial, failed or unauthenticated required matrix/manual proof | #1288 physical GUI matrix, authorized human signers, current release PR and merge-gate |

`Decision(PASS)` means only that this **isolated local predicate** is satisfied;
it is never permission to create a tag or publish a release. In particular, a
caller must authenticate every `verified=True` flag from the trusted GitHub
Actions API and independently check artifact SHA-256 against downloaded bytes.
It must never let a PR artifact assert its own provenance.

## Integration plan

1. Port the module and tests to `scripts/ci_cadence.py` and `tests/ci/` in a
   branch cut from **current main**, after reviewing their compatibility with
   ADR-0021, `ci_nightly_tag.py`, and `ci_release.py`.
2. Build a read-only trusted Actions API adapter (server-run-id, attempt,
   completed time, full SHA, branch/ancestry, required job steps, conclusion,
   and artifact download/hash validation). Fail closed on pagination errors,
   GitHub API downtime, later re-runs, and ambiguous attempts.
3. Produce redacted JSON and step summaries **without** enabling release gates.
   Keep existing Nightly `make check` + `make soak` + `make live` intact.
4. After #1285's scenario runner and #1283's explicit policy approval, add a
   weekly scheduled/manual lane. Use the same scenario runner with `--tier`
   and keep `make soak/live` during transition. Create immutable checkpoint
   tags only on *proved* full PASS with atomic no-overwrite semantics.
5. Freeze the biweekly candidate at the approved Tuesday cutoff, then connect
   #1288's physical-platform and manual sign-off evidence to the existing #527
   release PR. Do not re-point an existing candidate or bypass `merge-gate`.
6. Run the full repository `make check`, push a draft PR, mark Ready only after
   passing verification, respond to every OpenCode finding, and let Gate Queue
   auto-merge after `merge-gate=success`.

## Deliberately not done

- No independent `weekly.yml`/`biweekly.yml` is active.
- No trusted remote action, CAS, timer, credential, or artifact retention layer.
- No decision to supersede the existing ADR-0021 release policy: #1283 D1–D6
  and P1–P4 remain pending, apart from the already-approved version tags.
- No complete `make check` or physical Windows/macOS acceptance.
- Therefore **Issue #1284 must remain open**.
