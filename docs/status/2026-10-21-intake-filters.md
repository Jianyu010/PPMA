- 2026-10-21 — **PPMA holds back noise before the gate, and lets it in again (#952)**: the gate's
  verdicts are counted per event pattern (app, type, sender, list, label, repo, kind); once a
  pattern has 20 noise verdicts at 90% or more, the Commander may install an intake filter on it
  (`filters[]` beside `plans[]`, ADR-0042, proposed), and the Runtime then holds matching app
  events with no model call (a decision names the filter; 1 in 25 still goes to the gate as a
  probe). The Commander lifts a filter when the surface shows those events matter, and a lift
  re-reads up to 50 held events, durably. `GET /_local/filters` lists every filter and what it
  held; Gmail facts now carry their labels and List-Id.
