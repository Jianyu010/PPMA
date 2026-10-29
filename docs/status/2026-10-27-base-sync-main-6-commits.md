- 2026-10-27 — **#773 base sync: main's six commits** (r128): The base took main again, from
  `3e8f20f9` to `92b1948e`: `rev-list --left-right` reads `0 206` on the pushed tree and `main` is
  an ancestor of the base. No file conflicted, because main changed the Core and nothing the local
  model touches: `#1244` reads a sliced decide ask as the wake's part
  (`core/commander/decide_slice.py`, `call.py`, `prompts.py`), and `#1595` proves request-box
  Mission delegation with a scenario and two bound cases. The same commit corrects the r123 entry,
  whose `rev-list` pair said `0 204`: that was the merge commit's own reading, and the tree the
  entry ships in reads `0 205`, so the entry now says both rather than the wrong one.
