- 2026-10-30 — **A soak night now records which model answered, so a gateway that swaps the
  weights under a configured name is caught instead of read as a regression (#2097)**: a live
  `openai` night asks three fixed probes at temperature 0 and records the provider's `model` and
  `system_fingerprint`, the gateway URL without credentials, the shape of the usage block, the
  probes' answers as digests only, and one `model_fingerprint` hash over all of it
  (`tests/soak/fingerprint.py`). The previous night it compares with must carry the same
  fingerprint, so a changed model starts a new baseline and the comparison is `NO_BASELINE` with
  its reason rather than a breach against the wrong model; a provider that names no version is
  `unverified` and likewise not comparable. A fingerprint that moves under an unchanged name is
  `DRIFT`, and `scripts/ci_model_drift.py` files one `Model drift (<name>)` issue per
  `(name, old → new)` — it is marked in the body, so the second night of the same drift files
  nothing — while the old reports stay as history. A record or replay night makes no model call
  and records no fingerprint at all; a gateway error is `NO_DATA`, never a drift. The standard
  says the same of the baseline key (§8.4).
