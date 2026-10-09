# ADR-0001: Polyrepo; contracts published from the PPMA repo

- Status: Accepted
- Date: 2026-10-08

## Context
PPMA has sibling app projects (education, research) that depend on it — but must also be able to
run against other backends (Route A). The team is small and new to CI.

## Decision
- Separate repos: `ppma` (this repo), `education`, `research`, …
- The north contract lives in `ppma/contracts/` and is the **only** artifact app repos consume.
- *TS publishing paused by ADR-0015.* Published as `@ppma/contracts` (TS, GitHub Packages npm) and `ppma-contracts` (Python, pinned
  by git tag — GitHub Packages has no Python registry). Release = push tag `contracts-vX.Y.Z`.
- App repos pin an exact contracts version and upgrade by PR.

## Consequences
- A contract change is several PRs (ppma → release → each app). Accepted cost for clean ownership.
- Breaking-change detection in CI is mandatory (ADR-0010), since app repos can't be fixed atomically.
- Revisit if cross-repo churn dominates; merging repos later is easy with `git subtree`.
