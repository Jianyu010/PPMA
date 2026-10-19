- 2026-10-19 — **The About you panel is four cards that open (#778)**: *What PPMA knows* shows its
  four sections (what you told PPMA, what it worked out, work at hand, work done) as compact
  cards in a grid, each with its title, count and a one-line preview. Clicking a card — a keyboard-
  accessible button — opens that section's full list with a Back control; counts match the lists, and
  a growing section no longer pushes the others out of view. Loading and `?sample=1` are unchanged.
Every change worth knowing gets a status entry: a new file `docs/status/YYYY-MM-DD-<slug>.md`
holding one bullet, `- YYYY-MM-DD — **What is now true (#n)**: …` (how: `docs/status/README.md`).
Never edit this list by hand: one file per entry means parallel PRs never edit the same lines
(#809). Every night `scripts/ci_status_summary.py` (#731) folds the entry files, and any dated
entry still in this list, into one **Since the last nightly** entry here, through a PR; it moves
them verbatim to `docs/status-log.md` and deletes the files. The ten newest summaries stay here;
changes since the last night are in `docs/status/`. Each entry describes what was true on its
date; `ARCHITECTURE.md`, the ADRs and the specs say what is true now.
