- 2026-10-26 — **The Windows installer records the build version, not the floor (#1315)**:
  `scripts/install.ps1` wrote `install.version` from `pyproject.toml`, the floor, so a Windows
  install of nightly `ppma-v0.1.3` recorded `0.1.0` — the last stable — in `desktop.json`, and
  wrote no `share/ppma/install.json` at all, so `build_version()` (and the tray, `/_local/status`,
  provenance, the backup and export manifests and the bridge's release check) read
  `<floor>+unknown`. It now asks `src/ppma/common/version.py` the way `install.sh` does (a
  `ppma-vX.Y.Z` ref is its own version, else git, else the compare API, else the floor marked
  `+unknown`) and writes both records with the same values. The floor fallback reads `[project]`
  only, as `install.sh`'s `awk` does (#1269 F4). Both installers also take a `ppma-vX.Y.Z` tag as
  its own version when the module cannot run: a tag older than `version.py` — the current stable
  `ppma-v0.1.0` is one — has no module to ask, and `<floor>+unknown` would name a build PEP 440
  orders above that release (#1559 F1).
