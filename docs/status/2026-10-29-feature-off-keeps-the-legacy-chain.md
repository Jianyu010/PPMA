- 2026-10-29 — **With local routing off the router hands the ask back to the legacy chain
  (#773)**: the one-switch refactor (#1907) made the off state call the API peer directly, which
  took two things away from an install that never turns local routing on — the default. An Options
  ask stopped reaching System-1, because the peer is the main engine's own binding and the chain
  below is what dispatches a closed-option shape to the S1 slot; and the recordings written in that
  state moved from the plain request key to the per-engine namespace. Both are the feature-off
  identity §17.1 protects, and the spec already said so in three places written for the earlier
  code: "System-1's fast path stays a feature-off path", "the engine namespace is the router's, not
  the cassette's" (with the residue named rather than hidden — an off install that re-points its
  main slot still finds the previous engine's record under the plain key and serves it as
  `replay:<adapter>`), and §20 A01's per-leg namespaces, which exist "only while the router runs".
  Only `tests/bootstrap/test_local_leg_replay.py`'s own header and two of its cases had been
  rewritten to the opposite reading, and the spec was never changed with them, so the branch was
  asserting both at once. Off is `await self._inner.ask(request)` again: the request travels
  unchanged, nothing is measured, and delegating cannot reach the router's local leg — that leg is
  this module's own, not part of the chain below — so §8.3.1's "pure API" still holds, and an
  install with no main engine still ends as `EngineUnavailableError` from the chain rather than as
  a peer this router made up. Three cases in that file are red on the old branch and green now:
  `test_an_options_ask_with_the_switch_off_still_reaches_s1`,
  `test_a_re_pointed_main_still_serves_its_plain_key_record_when_the_switch_is_off` (both new, and
  the two halves of the contract that had no pin at all) and
  `test_a_replay_re_decides_the_route_and_does_not_serve_the_recorded_leg`, whose miss now names
  the plain key. The API-leg cases those two had been holding up moved to the state they were
  written for, routing on with nothing local bound — `_settings(attached=False)` plus `_api_only`,
  because `_stand_ins` patches the local build to hand back an engine whatever the install says —
  and `test_an_options_ask_with_routing_on_answers_from_main_not_s1` now uses the switch its name
  and docstring always claimed. Twelve cases in the file pass, the router, install-runner and GUI
  suites that this touched are green (226), and the routing, bootstrap, adapters and settings
  neighbourhoods are green apart from `test_claude_code_boundary`'s real-child timing case, which
  passes alone and starts no child under load.
