- 2026-10-31 — **Authenticated metric report publication survives staging cleanup errors (#1287)**:
  `ci_regression_evidence._write_new` keeps an already hard-linked, complete advisory report
  available when private temporary-file removal fails, without masking an original link error.
  Offline fault-injection tests cover both successful publication and destination collisions.
  This does not certify physical metrics or activate a performance release gate.
