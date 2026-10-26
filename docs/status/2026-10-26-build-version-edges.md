- 2026-10-26 — **Build versions fail closed at their edges (#1269)**: the installer now says
  why a rolling install fell back to the `pyproject.toml` floor (`+unknown`) instead of recording
  it silently, and reads that floor only from `[project]`. The release job reads the floor the
  same way, refuses a compare list shorter than the API's `ahead_by` rather than writing a short
  `devN` into the release notes, and keeps nightly patch tags out of the stable base. Offline
  regressions cover the warning, the scoped floor, the truncated comparison and the stable-base
  rule; no release gate or tag was changed.
