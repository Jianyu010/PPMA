- 2026-10-31 — **The impact map names the runtime seam scenarios (#2095)**: `impact.yaml` maps
  `src/ppma/runtime/*`, `src/ppma/bootstrap/*`, `src/ppma/hyper_agent/*` and `src/ppma/storage/*`
  to `runtime-delivery-recovery` and `runtime-engine-outage`, and lists both under the reservoir
  entry, so `python -m tests.scenarios check` (part of `make check`) accepts the map again after
  those scenarios landed for #2048 without a mapping.
