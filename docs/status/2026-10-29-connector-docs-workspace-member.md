- 2026-10-29 — **A file beside the packages is not a uv workspace member (#1981)**: the new
  `connectors/README.md` matched the workspace glob `connectors/*`, and
  `scripts/ci_suppression_gate.py` read every match as a package and failed `check` with
  "invalid uv workspace member path: connectors/*". `production_roots` now takes only directories
  from a glob (uv ignores the rest too), so a README, a licence or the README's PDF can sit beside
  the connectors; a pattern that matches no directory still fails closed as an unmatched member.
  Tests: `tests/ci/test_ci_suppression_gate.py` covers the file match and the all-files glob.
