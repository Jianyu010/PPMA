- 2026-10-23 — **Every `main` commit has a growing build version (#1262)**: PPMA's version is
  `X.Y.Z`, `X.Y` from the newest ancestor stable tag `ppma-vX.Y.0` (`0.0` before the first) and
  `Z` the commits since it (`git rev-list --count`, the compare API's `ahead_by`), computed by
  `ppma.common.version` and never written in a PR; `pyproject.toml` keeps the floor only the
  release PR sets. `scripts/install.sh` records it in `desktop.json` and `install.json` (the
  tray shows it), and `ppma --version`, `/_local/status` (`version`), provenance and the backup
  and export manifests report it (`+dirty` for a checkout with local edits, `<floor>+unknown`
  without history). Release notes name the build range they cover. ADR-0021 Amendment 13
  (Proposed) retires Amendment 4's backport patch for 0.x. Windows' installer still records the
  floor.
