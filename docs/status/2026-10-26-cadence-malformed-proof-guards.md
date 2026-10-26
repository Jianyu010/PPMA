# #1284 — malformed cadence proof inputs fail closed (2026-10-26)

This change hardens the existing **report-only** Nightly, Weekly, Tuesday
candidate, and release-evidence decision functions. Malformed JSON shapes
(non-object receipts, non-string step states, non-list receipt batches, absent
Decision objects, and invalid matrix sequences) now produce `BLOCKED` rather
than raising a type error or allowing a false PASS.

The strict offline tests intercept socket connections and exercise malformed
inputs against each stage. These tests do not establish a real Weekly run,
authenticated Actions artifact, or a stable-release authorization.

**No promotion is enabled.** Issue #1283's owner policy remains undecided;
the read-only cadence audit, immutable-ref staging helper, existing #527
release flow, PR Hygiene, merge-gate, and Gate Queue are unchanged.
The real full-Weekly runner, authenticated artifacts, Tuesday pin,
Thursday/Friday release evidence, and redacted failing-candidate tag audit
remain separate acceptance work under #1284/#1288.
