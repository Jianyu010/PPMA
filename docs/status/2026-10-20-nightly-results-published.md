- 2026-10-20 — **Nightly results are readable without the CI machine (#900, ADR-0035 Amendment
  1)**: each nightly run uploads `soak-<run id>-<attempt>` (the soak report, `soak.log`, and the
  night's cassette) and `live-<run id>-<attempt>` (`live.log`) as CI artifacts, kept 30 days; a
  night whose cassette is not marked `synthetic` uploads nothing, so no real data leaves the
  machine. Every run, on or off, writes a summary of each job's result and artifact to the run
  page. Upload and summary steps are `continue-on-error`, so they never turn a green night red.
