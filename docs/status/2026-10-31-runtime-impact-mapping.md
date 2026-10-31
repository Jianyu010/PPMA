- 2026-10-31 — **The impact map names the runtime seam scenarios (#2095)**: `impact.yaml` lists
  `runtime-delivery-recovery` and `runtime-engine-outage` under the reservoir entry, so
  `python -m tests.scenarios check` (part of `make check`) accepts the map again after those
  scenarios landed for #2048 without one; the anchor guard now asks for an anchor of every case the
  night actually reaches, read from the same slice as `applicable_rows(tier="nightly")`.
