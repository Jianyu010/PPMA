# 2026-10-26 — Report-only immutable Weekly checkpoint transaction (#1284)

Add `scripts/ci_cadence_refs.py` as a **standalone, unconnected** GitHub REST
create-only implementation for `weekly/YYYY-MM-DD` tags. #1283 approval is
required as an explicit input and no scheduled/manual workflow calls this API.
This cannot change `latest-weekly-pass`, a candidate, release selection, or
existing `ppma-v*` tags. The only possible GitHub write when explicitly
approved is one atomic POST to create a previously absent lightweight ref;
it NEVER patches, deletes, force-updates or retries an uncertain write.

Synthetic offline negatives cover a red/foreign proof, malformed date,
duplicate events, an existing conflicting SHA, concurrent competing creation,
uncertain response, malicious object shape and guaranteed zero-network tests.

**No actual rollback tag has been created or authorized.** Real full Weekly
proof, runner safety, monotone pointer updates, owner policy, platform/manual
#1288 and release #527 audit remain pending.

Use cases: not needed because this is disconnected CI safety infrastructure.
