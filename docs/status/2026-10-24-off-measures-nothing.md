- 2026-10-24 — **Switching the local feature off now stops the shadow too (#773)**: a request
  answered while routing was off was still offered to the local engine for comparison, because the
  router treated "the dial is off" as one condition with "no engine is attached". Handoff §20 R01
  asks for the legacy path and no new shadow when the feature is off, and §8.2's "disable local"
  stops routing and shadow tasks alike, so the two conditions are now separate: the feature off
  answers from the API, calls no local engine and counts the skip as `routing-off` (a new short
  reason in the diagnostics' `shadow.skips`, beside `switched-off` and `no-local`), while an
  enabled feature with no attached engine still counts `no-local`. The shadow's own switch keeps
  its meaning — an enabled feature with the switch off measures nothing — but it can no longer
  keep measuring a feature the owner turned off.
