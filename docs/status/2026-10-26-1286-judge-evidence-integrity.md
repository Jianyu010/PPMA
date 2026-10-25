# 2026-10-26 — Stochastic judge evidence integrity (#1286)

- Reject a forged `JudgeEvidence.passed` value (including a non-boolean string), malformed ambiguity, non-finite/non-float score, invalid SHA-256 digests, or a PASS claim that contradicts missing/forbidden facts or ambiguity.
- Such records are `BLOCKED` (invalid judge evidence), never a stochastic PASS. A genuine hard invariant failure still takes precedence; the normal pinned judge verifier and offline successful votes are unchanged.
- Added strict offline negative cases for malformed scores, digests, flags and contradictory fact lists. No model/network request, release policy, Nightly scheduling or runner configuration is changed.
- This is only a partial #1286 hardening step; real authorized, capped nightly/weekly/biweekly case evidence and #1283/#1284/#988 dependencies remain outstanding.
