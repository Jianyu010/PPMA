- 2026-10-28 — **Desktop launches retain owner-approved code mission settings (#1878)**: optional
  `mission_repos` and boolean `mission_code` in `desktop.json` reach the existing bootstrap
  settings with environment overrides. Invalid approvals fail at startup; Windows CLI consent
  stays session-only and PR delivery remains an owner-confirmed step.
