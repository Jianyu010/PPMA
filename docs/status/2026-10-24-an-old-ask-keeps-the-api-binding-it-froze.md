- 2026-10-24 — **An ask that froze one API binding is no longer answered by the provider saved
  after it (#773 §20 S08)**: the handoff line 280 freezes policy, profile, binding and deadline per
  ask and says an API switched from A to B must neither answer under B's clearance for A's ask nor
  swap the candidate mid-flight, but the router's API peer was a live view: it re-read the main
  slot on every send, and with local preferred the API leg is only reached after a local failure —
  seconds in which the owner can save another provider. That provider then answered the old ask,
  under its own trust check, in the place the ask had bound. `RuntimeAgent.main_peer()` now returns
  one ask's binding: it names the engine the slot held when the ask asked for it, and a send it is
  asked to make later goes to that same engine or is refused as an unavailable binding
  (`EngineUnavailableError`, zero sends, so the other target can still answer when it is there).
  The engine is compared with the trust check stripped (`_engine_behind`), so re-pinning the same
  engine — narrowing a clearance, revoking a label — is the same provider: the slot's *current*
  check is what the send runs, and a revoked clearance still stops that send (handoff line 387,
  §20 S02). A new ask asks for a new peer, so changing engines still needs no restart. Proven
  offline: an ask frozen on A, with B saved during the local leg's failure, ends as an unavailable
  binding with zero sends to either provider; a narrowed pin on the frozen engine raises
  `NotClearedError` with nothing sent; the next ask still uses B. What this does not prove is a
  live provider swap against a real API (no network in a gate), and the pin a newly saved provider
  inherits for review is unchanged here — this is the in-flight chain only. Part of #773.
