- 2026-10-25 — **The nightly starts again (#1325)**: the soak and live job caps are computed by a
  new `caps` job in `nightly.yml`, because GitHub expressions have no arithmetic and no max(): the
  arithmetic `timeout-minutes` expressions made GitHub reject the whole workflow file as invalid,
  so no nightly run had started since 2026-10-22. A test now fails on any arithmetic in a `${{ }}`
  expression anywhere in `.github/workflows/`.
