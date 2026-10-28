- 2026-10-28 — **The install and link attempts now record the flow policy their own PPMA publishes,
  so `flow_policy` can be decided there too (#1287)**: the live attempt has written `flow.json`
  (spec §7.3) since the previous slice; the other two entrypoints never read that route, so every
  install and link attempt left the tenth hard invariant unverified. `install_entrypoint.py` now
  reads `GET /v0/spaces/me/flow` (ADR-0033) from the installed release through `Server.call` and
  writes the answer as `flow.json` only when the status read that keeps the attempt's evidence
  already succeeded; a stable release that predates the route answers 404, which is optional
  evidence and not a failed install, and the name then stays unverified because `case_checks`
  needs both the policy and the rule-13 hold tally the status carries. `link_entrypoint.py` reads
  the same route from its own in-process PPMA with the owner token and writes it beside the three
  §7.3 reads. `Server.get` in `scripts/ci_upgrade.py` now refuses a 200 whose body is not a JSON
  object with an `UpgradeError` instead of letting `dict(...)` raise `TypeError` — or build a
  mapping out of pairs — inside the caller: the settle barrier polls that route, and a body it
  cannot use has to reach the attempt as an error it records, not as a crash that loses its
  evidence (#1902 F1). The barrier itself uses the lenient `install_entrypoint._object`: a poll
  that answered no object is "no state", so the stall window judges it and the attempt still
  writes its log and its `unsettled:` line. The policy is optional evidence but the three reads
  before it are not: the flow read runs after them, each read is bounded by what is left of the
  barrier's deadline (`_window`), and the optional read by `FLOW_READ_S` on top, so a route that
  hangs costs a short timeout instead of the case's budget — the attempt keeps its `status.json`,
  `ledger.json`, `feed.json` and `log.txt` and simply records no policy (#1908 F1). `Server.call`
  and `Server.get` take that bound as a keyword-only `timeout`, unchanged for every other caller.
  The offline tests cover the policy written from the installed server, a release without the
  route still passing with no `flow.json`, a flow route too slow to answer leaving the four §7.3
  files intact, a JSON `null` status recording a stall and `unsettled: 1` rather than crashing the
  worker, the read refusing a null, array or non-JSON body and passing its timeout through, and
  the link attempt writing the policy its app published.
