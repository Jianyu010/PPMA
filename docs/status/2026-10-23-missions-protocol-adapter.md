- 2026-10-23 — **Missions protocol adapter prepared (#1030, #1152)**: An injectable typed inbox
  maps Host-authorized snapshots, controls and inputs to Missions, preserving fenced attempt
  identity and separate control-result reporting. Matching committed starting intents can launch
  without treating a committed control ID as proof of execution. This depends on PR #1290's
  shared protocol; historical-attempt projection, empty revoke representation, result review and
  final Host wiring remain explicit integration prerequisites.
