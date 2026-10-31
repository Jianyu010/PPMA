- 2026-10-31 — **Fetched scripts come as their import closure (#2168)**: `ci_release` grew a
  comma-separated `from scripts import ci_cadence, ci_release_evidence, ci_upgrade`, and the
  evidence reader pulls in the release-matrix reader, whose module-level `try` imports the
  capability probe. The Nightly's `tag` job named six files, so every night since died on
  `ImportError: cannot import name 'ci_release_evidence'` before tagging; `release-ppma.yml` had
  the same gap. Both now fetch nine files, and their fetch steps and job timeouts follow the
  count. `tests/ci/test_workflow_script_fetches.py` reads every workflow's `for f in …` list and
  requires each fetched script's load-time closure (`tests/ci/script_imports.py`, `ast`-based:
  every name of a multi-name import, module-level `if`/`try` blocks) to be in that same list.
