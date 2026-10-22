- 2026-10-22 — **PPMA never sends in the user's name without asking, and health copy suggests a
  doctor (#1033)**: the contract adds `effect: send` (a message to other people, such as mail or
  chat). `should_auto_execute` always asks for it, whatever the confidence, a learned threshold or a
  pinned entry (ADR-0006 Amendment 1, accepted by the owner). `external` stays threshold-routed. The
  Commander's decide framing, and the converse and request-box framings, tell the model that text
  about the user's health describes what was seen, suggests a doctor, and never diagnoses or names a
  condition. `tests/api/test_system_health_copy.py` checks the framing reaches the model; a
  `tests/live` test checks a real model's copy.
