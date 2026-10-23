- 2026-10-22 — **A re-folded settled code report keeps its omissions and their types (#1234)**:
  folding a settled report again no longer nests its `also` bookkeeping inside a parent's `also`
  item or drops its recorded count, and the new optional `also_omitted_types` payload field says
  which types were left out, so the replay's "left out of `also`" column counts and names them.
