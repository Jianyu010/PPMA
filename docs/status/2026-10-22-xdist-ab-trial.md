- 2026-10-22 — **The xdist 1-vs-2-worker question is measurable (#814)**: `scripts/ci_xdist_ab.py`
  runs the whole suite in AB/BA/AB rounds and reports true wall time, child CPU seconds and
  sampled peak resident memory of the process tree (PSS where available, else `VmRSS`), plus a
  JUnit fingerprint of case identities and skip placement that invalidates a faster run covering
  different work. Each run is isolated (HOME, temp, caches, credential-shaped variables removed),
  a timed-out run and an interrupted harness (Ctrl-C or SIGTERM) kill the whole process group,
  and `summary.json` is replaced atomically after every run, and written once more from the
  runs that finished if the harness is interrupted, so a cancelled job keeps its evidence. A manual `Perf xdist A/B` workflow runs it on the
  self-hosted runner; it is not a required check, not part of `make check`, and no default worker
  count changed. `pytest-xdist==3.8.0` is installed by `uv run --with` for that run only, so no
  lockfile or default environment changes either. Adoption still needs the documented green
  trial.
