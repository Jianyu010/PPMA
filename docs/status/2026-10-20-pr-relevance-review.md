- 2026-10-20 — **PR relevance review gate (#924):** after five merged PRs
  or a material linked Issue/dependency change, an old PR requires a fresh
  maintainer `pr/still-relevant` attestation. Gate auto, the merge planner and
  the pre-merge verification check current evidence; the 15-minute sweep
  deduplicates repeated evaluations while each preflight reads fresh facts.
  Body edits use GraphQL `lastEditedAt`, and declared same-repository
  dependency chains have bounded cycle-safe traversal. New Issues receive model-ranked,
  allowlisted candidate links only as nonbinding suggestions.
  See ADR-0043 and LABELING.md. The label is provisioned by the existing
  label-lint workflow on manifest push or maintainer dispatch.
