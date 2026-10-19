- 2026-10-19 — **Configure your model reads back saved settings (#780)**: a saved slot shows a
  read-only summary of its backend, URL, model and key state, and Save becomes Update until the
  fields are reopened and saved again; unsaved slots stay editable. The provider selector is
  renamed Backend with an API choice, and the usage warning threshold is a free-form number field
  (any non-negative integer, decimals round, 0 = Off) with quick 10k/20k/50k/100k buttons that
  fill it, persisting arbitrary values under the same browser key.
Every change worth knowing gets a status entry: a new file `docs/status/YYYY-MM-DD-<slug>.md`
holding one bullet, `- YYYY-MM-DD — **What is now true (#n)**: …` (how: `docs/status/README.md`).
Never edit this list by hand: one file per entry means parallel PRs never edit the same lines
(#809). Every night `scripts/ci_status_summary.py` (#731) folds the entry files, and any dated
entry still in this list, into one **Since the last nightly** entry here, through a PR; it moves
them verbatim to `docs/status-log.md` and deletes the files. The ten newest summaries stay here;
changes since the last night are in `docs/status/`. Each entry describes what was true on its
date; `ARCHITECTURE.md`, the ADRs and the specs say what is true now.
