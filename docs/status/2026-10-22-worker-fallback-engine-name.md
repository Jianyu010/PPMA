- 2026-10-22 — **A fallback run names its engine (#1054)**: with nothing checked in, the roster's
  fallback now records the engine it ran as (`FallbackEngine`: `fallback`, or the main agent's
  engine and model), so the Worker writes it back and a switch between the fallback and a roster
  engine resets with reason `model`. The trust generation now travels beside the engine identity
  (`preferred_trust_generation`, ADR-0041 Amendment 2) instead of inside it, so an engine switch
  is never misreported as a `trust` reset; `reset_reason` compares engine and model first. A
  Worker stored with the older ` trust=<n>` suffix keeps its engine through the Core's write-back,
  and the configured main engine's fallback identity is read before each run, so its runtime model
  or trust changes are recorded and a change made mid-mission cannot rename the engine that
  answered. A queued dispatch record from before the change still gates the roster's keep on the
  generation inside its stored engine string. An engine manager with no `main` view reads like an
  unconfigured slot: the fallback run goes on with the bare identity instead of failing the
  mission on an identity lookup.
