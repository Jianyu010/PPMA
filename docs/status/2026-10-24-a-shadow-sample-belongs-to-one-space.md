- 2026-10-24 — **A converse pair is one space's private sample, and no other space's reply may use
  it (#773 §18.3, §20 A06)**: §18.3 says the private samples of different users/spaces are by
  default not mixed, but a pair carried no space at all — it was keyed by the adapter's request id,
  and a CLI session name is reused across spaces, so one space's case could be counted twice while
  the other's was dropped as a duplicate. The turn's space now rides on the ask
  (`AskRequest.space`, routing metadata no adapter renders), and the store keys every pair by
  `(space, request id)`: the same request id in two spaces is two cases, a retry inside one space
  is still one, and the counters gain `by_space` so a mixture cannot hide inside a total. A space
  whose name nobody stated is `None`, which is a statement about the ask rather than a wildcard
  named `"unstated"`, and it never joins a named space's count. The same space is compared when a
  finished local run is promoted into a reply an API failure left unanswered: a pair drawn in one
  space no longer answers a turn in another, which sends that turn's own question to the local
  engine as the ordinary backup instead of quoting someone else's answer. `profiles` follows: one
  §18.3 profile per space and local engine, keyed `space/engine`, so §10.3 point 4 reads a space's
  own evidence instead of a pooled score in which a space of easy, formal turns could open the
  dial's middle for a space of private, hard ones; the evidence inside still names the engine,
  because that is what E04 is about and a space is a place, not a model. A total across spaces can
  still be read as traffic, but no per-space figure is derived from it. The space is deliberately
  not part of `ask_request_key`: it is a fact the model never sees, and folding it in would
  invalidate every recorded answer. Nothing in this changes how a reply is routed — the router
  still hands no evidence to the dial. Part of #773.
