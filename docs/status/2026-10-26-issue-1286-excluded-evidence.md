# 2026-10-26 — #1286: excluded stochastic case integrity

Follow-up to merged #1356, #1392 and #1441. Offline stochastic scenario
aggregation now distinguishes benign `retired` / `not_counted` lifecycle
exclusions from corrupted or stale evidence in a selected but excluded case.
A non-counted BLOCKED/STALE case with any other reason vetoes a sibling
PASS as BLOCKED; an independently known hard-invariant failure still wins
as FAIL. A mathematically impossible counted quality vote also stays FAIL
even alongside incomplete/excluded evidence; missing selected cases remain
potential successes when deciding whether the vote is already impossible. No model, network, release gate, or runner is invoked by the
new regression tests.

This is a **Part of #1286** hardening change, not acceptance completion.
The three real authorized/budget-capped cadence runs, exact SHA and
model/judge/prompt/rubric pins, per-case attempts, human triage and trusted
Artifacts remain dependent on #1283 policy and #1284/#988 execution lanes.
Do not close #1286 until those proofs exist.
