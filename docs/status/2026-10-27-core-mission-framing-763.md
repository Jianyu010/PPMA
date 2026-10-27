- 2026-10-27 — **The Core owns mission framing and the answer shape (#763)**: ADR-0028
  decision 4's exception is removed. `core/mission_control/framing.py` holds `MISSION_FRAMING`
  and `MISSION_ANSWER_SCHEMA` (the shared `ports.mission.MissionAnswer` model);
  `DispatchEnvelope` carries both in two optional fields (`instructions`, `answer_schema`) that
  every runtime envelope fills; both mission harnesses render the framing verbatim and validate
  against the Core's shape, the `WorkspaceHarness` adding only its sandbox paragraph and
  `artifacts` field; a mission with no framing fails closed. Migration is additive (`""` /
  `None` defaults), and the conformance kit covers both harnesses.
