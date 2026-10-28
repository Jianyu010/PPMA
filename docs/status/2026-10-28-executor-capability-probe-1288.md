- 2026-10-28 — **A release-matrix row's session is now proved by the executor's own probe (#1288)**:
  `executor.session` and a #988 route named a required capability without anything checking it, so a
  hosted or headless machine could stand behind a row it could never prove. `scripts/ci_capability_probe.py`
  records what the machine under it can positively confirm — a Linux x11/wayland session whose
  display socket really exists, a Windows window station with a monitor, a macOS main display are
  desktops; everything else, including an exported `DISPLAY` with no socket and a failed probe, is
  `headless` — and `e2e-evidence.yml` writes that record beside the receipt as `capabilities` before
  the routed run, which the producer reads into memory first so the target cannot rewrite it.
  `scripts/ci_release_matrix.py` treats the row's session as a minimum (a desktop-capable executor
  still proves a headless row) and refuses a receipt whose probe is missing, omits a key, names
  another schema or platform, contradicts its own session and display, proves no desktop where one
  is required, or carries no method or timestamp: the row is `BLOCKED` with the reason, never
  `PASS`. Nothing
  gains authority — every report still says `release_allowed: false`, the manifest policy stays
  `proposed`, and the owner-side rows (#527 release feed, Tue–Thu scheduling, release tagging,
  a bad-installer FAIL path) remain untouched.
