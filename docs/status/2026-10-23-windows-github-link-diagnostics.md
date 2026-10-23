- 2026-10-23 — **Windows Git & GitHub setup validates identity before linking (#1256)**:
  the installer no longer requires Task Scheduler to exist before installing a connector
  (the supported per-user Run-key fallback remains available). A new read-only
  ppma-code --check-auth probes only GitHub's /user using the connector's saved token,
  not an activity search, and reports safe authentication, access or network failures.
  The one-command PowerShell setup verifies this before starting and pairing the app,
  honors an explicit PPMA owner token, and distinguishes authentication, discovery and stream
  failures. Offline regressions cover no-token, 401/403/502, transport refusal, no activity scan,
  and source-script invariants. Real Windows desktop acceptance remains an independent check.
