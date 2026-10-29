- 2026-10-29 — **A blocked GUI lane stops re-syncing, and a slow CN link gets more time (#1921)**:
  dispatch `40803266790` on `main` at `a2484bc6` failed its cold `uv sync` on a 1.2 MB wheel
  (`distlib`) after four retries at uv's 30-second default, and the two `always()` validators then
  re-downloaded the dev group over the same link, hit their five-minute cap and left a uv lock that
  failed the verifier. Every `uv` step in `gui-report.yml` now sets `UV_HTTP_TIMEOUT` to 120
  seconds, and the case, validator and verifier steps run only when the install and the browser
  succeeded, so the blocked path produces the `not-run.json` receipt in seconds instead of spending
  the job budget. The receipt itself worked in that run: `.ppma/gui-results/not-run.json` was
  written and uploaded, naming `install=failure`.
