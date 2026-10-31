- 2026-10-31 — **No scheduled lane can select two reservoir rows; one is now a manual checklist
  (#2208)**: `install-clean/windows-stable` declared `platforms: [windows]` in a `case.yaml`, while
  every automated lane passes `--platform linux` and `install_entrypoint.py` drives
  `scripts/install.sh`, so nothing could ever run it — and §12 already describes that scenario as
  "plus a manual `case.md` per platform", so the yaml was what disagreed with the design. The
  automated row keeps its history as `status: retired` with a `retired_reason` (hygiene's
  retirement rule), and the coverage moves to `windows-stable-manual`, a manual checklist
  (`case.md`, windows, `differs_by: route`, 30 minutes) with the Goal / Setup / Steps / Pass when /
  Fail when sections and a sign-off note: the installer's channel, its checksum, startup from the
  installed location, a saved and tested model, a restart that keeps the data directory, and an
  uninstall that leaves no process or stale autostart entry. It starts in `probation` like every
  new case (§10), so it is not counted until its first PASS sign-off; from that sign-off D10's
  required Windows row is a `counted` manual case, and the biweekly blocks on a missing or stale
  one instead of carrying a row no run could ever fill. The other case, `backends-same-answer/jiuwenswarm-request`, stays
  automated and unchanged: both live lanes map `SOAK_AGENT=jiuwenswarm` to `--backend jiuwenswarm`,
  so it executes whenever the row is pinned — the default row is `openai-compat` (§1), which is
  configuration, not a missing lane. §12 now says both out loud. `install-clean` keeps its three
  Linux cases, and the reservoir still counts the three distinct cases §11.1 asks for (the checklist
  counts as one, #1291).
