- 2026-10-29 — **A fresh install takes the newest release, and every release carries signed
  connectors (#1962)**: `scripts/install.sh` and `scripts/install.ps1` default `PPMA_CHANNEL` to
  `nightly`, so an install with no environment resolves the newest `ppma-vX.Y.Z` tag — the build
  the full nightly proved — while `stable`, `main` and `PPMA_REF` keep resolving as before.
  `scripts/ci_connectors.py` attaches the signed index to the newest `REPAIR` releases, stable or
  nightly, and `ppma_bridge.connector_download.release_of` reads the installer's record (a `ref`
  of `ppma-v<version>` with a `X.Y.Z` version) instead of the distribution's metadata, which
  reads the last stable release for every nightly because each tag's wheel is built from its own
  tree, and `connector_install`'s `Installer` takes that same version on the `ppma-bridge connect`
  path; the Ed25519 signature, the index's `ppma` and the wheel's sha256 verify unchanged. ADR-0021
  Amendment 19 supersedes Amendment 14 points 4 and 5 and Amendment 18 point 5.
