- 2026-10-20 — **ADR-0041's defaults are measured (#786)**: the proposed Workers ADR now says a
  cached prefix lives 10–15 minutes, renewed by use (no keep-alive calls); compaction at 2× the
  base (1.5× or fresh for Workers whose inputs mostly miss the cache), with a handoff note that
  carries no superseded values; a base of linked entries plus one hop; transcripts only for the
  same work ID, tool output stripped; idle timeout 7 days, cap 512 evicting the longest idle;
  retirement on `app.holder{closed: true}`; and a roster that prefers the Worker's engine and
  model without downgrading a hard dispatch. Still Proposed; no code changes.
