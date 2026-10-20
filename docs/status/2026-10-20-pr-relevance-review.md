- 2026-10-20 — **PR relevance review gate (#924):** after five merged PRs
  or any linked Issue state/metadata change, an old PR requires a fresh
  maintainer `pr/still-relevant` attestation. Gate auto, the merge planner and
  the pre-merge verification check current evidence; the 15-minute sweep
  and merge/Issue events wake re-evaluation. New Issues receive model-ranked,
  allowlisted candidate links only as nonbinding suggestions.
  See ADR-0042 and LABELING.md. The new label is synced by
  `scripts/sync-labels.sh` before enabling the gate in production.
