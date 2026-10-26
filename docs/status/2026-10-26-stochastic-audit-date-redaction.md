# Stochastic scenario vote date and hard-invariant audit filtering (#1286)

- Offline scenario aggregation rejects cross-day and malformed `assessed_on` values before counting case votes; the trusted report input requires an exact date (not a timestamp).
- Malformed `quarantine_until` metadata in active/probation/quarantined/retired cases is BLOCKED with a redacted, auditable report; known hard failures still win even when the date is malformed.
- A report records all independently required hard checks and any additional failed hard checks, but omits unsolicited successful check names from untrusted attempt metadata. Additional hard failures still veto a scenario vote.
- Strict synthetic zero-network negative tests cover mixed assessment dates, malformed dates, forged extra successful check names, and retention of extra failures and trusted required successes.
- This is a small follow-up to merged #1356 and #1392 (OpenCode F6–F8); it does not add a live runner, model calls, workflow, or release gate. The full #1286 acceptance still depends on owner policy #1283 and #1284/#988 budgeted three-cadence E2E evidence.
