- 2026-11-02 — **ADR-0033 Amendment 3 accepted by the owner (#447)**: the reduced-context retry
  is now an accepted activation of decision 9's later Core feature rather than a proposal. The
  amendment's text is unchanged; its header, the ADR's `Amended:` line and the closing note record
  the acceptance (owner, 2026-11-02). The fail-closed behaviour it requires wherever the reduction
  is not proven stays as shipped, and the offline matrix
  (`tests/core/ingestor/test_reduction.py`, `tests/core/commander/test_reduction.py`,
  `tests/core/test_asking.py`) remains the evidence for it. No code or behaviour changes with this
  entry.
