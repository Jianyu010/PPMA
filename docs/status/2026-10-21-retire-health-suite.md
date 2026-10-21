- 2026-10-21 — **PPMA no longer needs the health suite (#1028)**: `tests/native_app/` is a
  minimal native App on the bridge SDK. `make conformance-linking` always starts it, so the
  native-app link, fact and unlink test runs in every `make check` instead of being skipped
  without `--suite`. `scripts/bridge_smoke.py` runs on it with no suite checkout. The suite-only
  user demo (`scripts/bridge_demo*.py`, `start-demo.cmd`) and `ci_hygiene.py`'s suite photo
  rules are gone. The suite repo is archived, its hp-laptop runners are removed, and its four
  still-relevant issues moved to PPMA (#1031–#1034).
