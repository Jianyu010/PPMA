- 2026-10-23 — **A green nightly is a tagged version; stable is X.Y.0 (#1303)**: ADR-0021
  Amendment 14 supersedes Amendment 13's format. A `main` commit reads `X.Y.(Z+1).devN`, `N` the
  commits since the newest ancestor `ppma-vX.Y.Z` tag, stable or nightly (`0.1.1.dev37` after
  `ppma-v0.1.0`; `0.0.1.devN` with no tag). The nightly's new `tag` job
  (`scripts/ci_nightly_tag.py`) tags a green full night's commit `ppma-vX.Y.(Z+1)` through the
  REST API, once and never moved, and skips red, partial (soak off), already-tagged and stale
  runs. Stable means `X.Y.0` only in `install.sh`/`install.ps1`, `ci_release.py` (whose notes
  now name the nightlies covered), the upgrade test and `ci_connectors.py`.
  `PPMA_CHANNEL=nightly` installs the newest `ppma-vX.Y.Z`, and the tray updates within it. A
  nightly install offers only the connector wheels it ships, no download.
