# 2026-10-26 — #1284 Nightly evidence identity revalidation

## Scope

Harden the existing read-only cadence evidence path. The Actions run identity
checked before collecting jobs/artifact ZIP bytes must be checked again at
each final server refresh. A green conclusion and unchanged attempt number
are insufficient if `id`, `head_sha`, `head_branch`, `path`, or `event`
no longer matches the originally authenticated main Nightly.

The shared `_completed_nightly_identity` predicate is used by
`nightly_from_actions`, `artifact_from_actions`, and the final audit
refresh. All mismatches return BLOCKED; the audit never promotes or tags.

## Regression evidence

Added synthetic strict socket-disabled negatives for the five identity
fields at each race boundary (Nightly job receipt, Artifact ZIP check,
and final complete-audit refresh). Previous attempts, failed ZIPs, and
mismatched sources must remain non-authorizing.

Focused tests: `python3 -m pytest -q tests/ci/test_ci_cadence_actions.py
tests/ci/test_ci_cadence_audit.py`.

Only actual exact-HEAD CI/check may establish a complete remote `make check`
result. This document does not claim a real Weekly PASS.

## Release boundary

`#1283` owner policy is pending and `#1288` real GUI/manual matrix
acceptance is unfinished. No weekly checkpoint ref, mutable pointer, frozen
Tuesday manifest, release PR, stable tag, gate or workflow trigger is changed.
#1284 remains OPEN; existing #527 and Gate Queue remain authoritative.
