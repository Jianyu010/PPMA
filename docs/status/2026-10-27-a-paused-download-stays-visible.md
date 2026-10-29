- 2026-10-27 — **A paused download stays on the page (#773)**: `watchedInstall` keeps a paused job
  in the poll on purpose — that phase stopped without ending, so it is the one thing on the model
  page that still owes the owner a press. The card, though, drew a job only while it was walking or
  the chosen model was its own, so a paused download belonged to neither branch: reopening PPMA with
  another model current left the bytes on disk and no row and no `Continue` on the page. A stopped
  download is not last week's failure; it has a next step, so `installBlock` now draws it whoever is
  current. New test: the same paused record is rendered twice, once with `custom:local` current and
  once with its own model; both draw `qwen3:8b · Paused` with exactly one `Continue`, and neither
  offers `Stop the download` (nothing is walking) nor an attach (that step is only for
  `ready_unprofiled`). Restoring the old two-branch gate fails it on the row being absent.
  `tests/api/test_gui_preference.py`: 32 passed.
