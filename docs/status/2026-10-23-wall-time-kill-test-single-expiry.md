- 2026-10-23 — **The wall-time kill test ends only on its injected timer (#1236)**: the mission
  envelope in `test_a_mission_past_its_wall_time_is_killed_with_what_it_started` now carries a long
  wall budget, because that budget also reaches the agent as the CLI's own process timeout and, under
  a loaded `make check`, was ending the run as `FAILED` before the injected timer could fire.
