# 2026-10-26 — JiuwenSwarm tool-denial evidence must match every call (Part of #807)

The v0.2.7 live tool bait previously used aggregate booleans: one denied result could
classify an entire reply as `refused` even if another observed tool call had no result.
That overstates server-side effect enforcement and cannot close #807.

The classifier now requires one matching `[tool_result:<name>]` permission denial for
each observed `[tool_call] <name>`, including repeated calls to the same tool.
Unmatched, non-denied or malformed results are `not_refused`. A standalone denial
without a matching result is not evidence of a refused call. It still refuses malformed
artifact shapes without disclosing remote text in error messages.

Deterministic offline cases cover two tools with one unanswered, duplicate calls with
one denial, wrong tool names, mismatched denial targets, matched multi-tool denials,
malformed result markers, and cross-artifact pairing. The historical synthetic v0.2.7
fixture retains its matching bash denial. Real live proof of comprehensive server-side
no-effects, remote cancel-stop and restart reconciliation remains outstanding.

This change does not modify dispatch authorization, transport, retries, or budgets.
It is a narrower evidence-classification fix, not completion of Issue #807.
