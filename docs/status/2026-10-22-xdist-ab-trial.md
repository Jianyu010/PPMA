- 2026-10-22 — **The xdist 1-vs-2-worker question is measurable (#814)**: `scripts/ci_xdist_ab.py`
  runs the whole suite in AB/BA/AB rounds and reports true wall time, child CPU seconds and
  sampled peak RSS of the process tree, plus a JUnit fingerprint that invalidates a faster run
  covering different cases. Each run is isolated (HOME, temp, caches, credential-shaped variables
  removed) and a timed-out run is killed with its process group. A manual `Perf xdist A/B`
  workflow runs it on the self-hosted runner; it is not a required check, not part of
  `make check`, and no default worker count changed. `pytest-xdist==3.8.0` is installed by
  `uv run --with` for that run only, so no lockfile or default environment changes either.
  Adoption still needs the documented green trial.
