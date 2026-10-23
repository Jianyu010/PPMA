- 2026-10-23 — **Every `main` commit has a growing build version (#1262)**: a rolling build is a
  dev build of the next release, `X.(Y+1).0.devN` (`0.2.0.dev137` after `ppma-v0.1.0`,
  `0.1.0.devN` before it), `N` the commits since the newest ancestor stable tag `ppma-vX.Y.0`
  (`git rev-list --count`, the compare API's `ahead_by`), computed by `ppma.common.version` and
  never written in a PR; `pyproject.toml` keeps the floor only the release PR sets.
  `scripts/install.sh` records it in `desktop.json` and `install.json` (the tray shows it), and
  `ppma --version`, `/_local/status` (`version`), provenance and the backup and export manifests
  report it (`+dirty` for a checkout with local edits, `<floor>+unknown` without history);
  restore orders dev builds by PEP 440. Release notes name the dev builds they cover. ADR-0021
  Amendment 13 (Proposed) retires Amendment 4's backport patch for 0.x. Windows' installer still
  records the floor. Its format was superseded the same day by #1303 (Amendment 14).
