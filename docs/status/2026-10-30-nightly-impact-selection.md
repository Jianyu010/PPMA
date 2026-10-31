- 2026-10-30 — **A night can now run the reservoir's protected core plus the cases its changed
  paths touch, and sample the rest instead of spending the whole call cap on every case (#2095)**:
  `tests/scenarios/impact.yaml` maps repository path globs to scenario and case IDs, and
  `python -m tests.scenarios check` validates it against the reservoir — an unknown ID, or a
  non-retired scenario no entry names, fails offline. A case may carry `anchor: true`; the field
  is selection metadata, so it never changes that case's `case_hash`. `scripts/ci_scenario_select.py`
  is the pure selector: the protected core is every anchor, every case of a nightly-floor scenario
  and every deterministic `fake`-only case, the changed paths (from the last green Nightly's SHA to
  the candidate) add their mapped scenarios and cases, and 25% of what remains is drawn from the
  candidate SHA, so a plan is reproducible from its JSON. A missing, invalid or stale mapping, and
  any changed path no entry matches, select every applicable case rather than a smaller set; weekly
  and biweekly ignore selection and still run everything. `python -m tests.scenarios run --impact
  --changed-paths-file ...` records the selection and its reserved calls in `scenario-execution.json`;
  a 10% shadow sample of the live cases left out runs once, never enters the verdicts or the
  cadence bar, and a failure files — or, when one is already open, comments on — a single
  `source/nightly` `Selection missed (<scenario>/<case>)` issue. Nothing here spends a model call:
  the nightly lane itself stays unwired until the #1286 migration lands, so this PR activates no
  cadence gate and no paid run.
