# Weekly execution lane: non-promoting integration (#1284)

This change extends the existing Monday 03:00 UTC / manually dispatched
.github/workflows/cadence-evidence.yml. It **does not** turn the existing
read-only audit into a release gate. The audit job authenticates a completed
Nightly main SHA, its exact attempt and soak/live ZIP digests using the
GitHub Actions API. Only after that job succeeds does weekly fetch the
**immutable 40-hex SHA**, never main or a moving branch.

The new job attempts the pinned tree's uv sync, make check, full
tests.scenarios run --tier weekly, make soak and make live, in that
order. Mandatory failures fail the job. The soak and live steps cannot start
unless the scenario runner succeeded; `make live` additionally requires a
successful soak and an uncancelled run. This avoids spending live-model calls
on a manifest that is only documented and has no executor, or after a
known failed/cancelled soak. The self-hosted job runs setup-uv unconditionally.
SHA selection and receipt-generation Python execute outside the reusable
workspace with `PYTHONSAFEPATH=1`, preventing cwd stdlib shadowing.

**Known blocking dependency:** as of 2026-10-26, #1285's checked-in
tests/scenarios/__main__.py accepts only check and index; the scenario
cases are documented, not executable. Thus the new Weekly lane will
**fail closed** at the scenario execution step until the runtime runner is
implemented and the selected Nightly SHA contains it. This is a genuine
execution job with an explicit BLOCKED receipt, **not** a successful full
Weekly suite and not permission to advance a rollback tag.

The only uploaded artifact is weekly-execution.json (30 days). It
contains the selected SHA, authenticated Nightly run/attempt, bounded
step outcomes, and a fixed redacted reason. It contains no raw model
transcripts, tokens, private prompts or live logs. Its verdict remains
BLOCKED even if all job steps eventually succeed: trustworthy
**Weekly** artifact-digest/manifest attestation and #1283 policy approval
are separate requirements. No tag/ref write, candidate freeze or #527
release preparation is performed; the job's token is read-only.

## Remaining acceptance gates

1. Implement and verify the real scenario runner and its SHA/fixture/model
   evidence (#1285 follow-up / #1286); retain hard-invariant failures.
2. Authenticate every mandatory Weekly receipt/artifact on the same SHA,
   including retry/attempt identity; verify the full run on a real runner.
3. After #1283 owner approval, wire ci_cadence_refs.py to a fully proven
   Weekly PASS to create weekly/YYYY-MM-DD atomically. Never rewrite tags.
4. Resolve latest-weekly-pass without unsafe REST PATCH races; use an
   enforceable single writer or a derived immutable-tag view.
5. Implement Tuesday candidate SHA and environment pin persistence,
   Thursday #1288 matrix/manual evidence, and Friday #527 exact-candidate
   release gating only after owner approval.
6. Demonstrate a failing candidate with **zero stable tags**, and a
   redacted end-to-end audit, before closing #1284.

The existing Nightly, merge-gate, Gate Queue, #527 release machinery,
and stable tag permissions remain unchanged. The ppma-gate runner hook
already allows the existing cadence-evidence.yml from main; host hook
deployment must be checked before treating an Actions job as executed.
