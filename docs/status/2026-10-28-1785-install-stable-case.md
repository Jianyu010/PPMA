- 2026-10-28 — **The stable clean-install case is automated (#1785)**: `install-clean/linux-stable`
  runs `tests/scenarios/install_entrypoint.py`, which installs the current `ppma-vX.Y.0` through
  its own `scripts/install.sh` into a fresh home and starts the installed `ppma` on the fake agent
  (zero calls). `cadence-evidence.yml`'s new `stable` step pre-fetches the tag's API tarball and a
  checksum-verified Electron zip with the job token; the case child gets only the directory
  (`PPMA_SCENARIO_STABLE_RELEASE`) and is BLOCKED without it. The case stays `probation`.
