- 2026-10-25 — **A replayed take re-decides the route, and a take has one dial (#773)**:
  record/replay is kept per engine leg (§17), and the legs are why a local answer cannot be served
  to the API leg. Whether the router also runs again on replay was never pinned at the composition
  root: the tests that put the router outside two hand-built tapes covered a composition `build()`
  does not build, and the handoff's finding A01 read the cassette as sitting outside the router
  and short-circuiting it. It does not. `TallyAgent` only *reports* the cassette — it counts hits
  and misses and never looks one up — so `build()`'s replay chain is a router over two taped legs:
  with the dial at 0 the local answer is recorded, and the same file replayed at 100 asks the API
  leg, finds no record of its own, raises `ReplayMiss` naming that leg's key, and reaches no
  engine at all; replaying again at 0 from that same file still answers `replay:local`. A new
  composition-root test pins exactly that pair, and it fails if the dial is pinned to one end, so
  the miss is the route and not an empty tape. The other half of the same fact is worse and is now
  written down where it belongs: the two per-leg namespaces exist only while the router runs,
  because §17.1 keeps feature-off on the legacy plain key, so an install with routing off that
  re-points its main slot still finds the previous engine's recording. That residue is finding
  A01's real content, and it stays until the owner versions the plain key for every agent on the
  system.
